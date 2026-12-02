# SPDX-License-Identifier: Apache-2.0
"""Cgroup v2 degradation used when sched_ext is unavailable."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


@dataclass(frozen=True)
class CgroupConfig:
    enabled: bool = False
    path: str = "ace.slice"
    cpu_weight: int | None = None
    cpu_max: str | None = None

    @classmethod
    def from_dict(cls, data: dict | None) -> "CgroupConfig":
        values = data or {}
        weight = values.get("cpu_weight")
        cpu_max = values.get("cpu_max")
        return cls(
            enabled=bool(values.get("enabled", False)),
            path=str(values.get("path") or "ace.slice"),
            cpu_weight=None if weight is None else int(weight),
            cpu_max=None if cpu_max is None else str(cpu_max),
        )


class DegradationController(Protocol):
    def apply(self) -> dict:
        """Apply the degraded-mode controls and return a loggable result."""


@dataclass(frozen=True)
class NoopDegradation:
    reason: str = "disabled"

    def apply(self) -> dict:
        return {"ok": True, "applied": False, "reason": self.reason}


@dataclass(frozen=True)
class CgroupDegradation:
    config: CgroupConfig
    root: Path = Path("/sys/fs/cgroup")

    def apply(self) -> dict:
        if not self.config.enabled:
            return {"ok": True, "applied": False, "reason": "disabled"}

        try:
            target = self._target()
            values = self._values_to_write()
        except (OSError, RuntimeError, ValueError) as exc:
            return {
                "ok": False,
                "applied": False,
                "path": self.config.path,
                "error": str(exc),
            }

        if not target.is_dir():
            return {
                "ok": False,
                "applied": False,
                "path": str(target),
                "error": f"cgroup target not found: {target}",
            }

        written: dict[str, str] = {}
        try:
            for name, value in values.items():
                (target / name).write_text(value, encoding="ascii")
                written[name] = value
        except OSError as exc:
            return {
                "ok": False,
                "applied": bool(written),
                "path": str(target),
                "writes": written,
                "error": str(exc),
            }

        return {
            "ok": True,
            "applied": True,
            "path": str(target),
            "writes": written,
        }

    def _target(self) -> Path:
        raw = self.config.path.strip()
        if not raw:
            raise ValueError("degradation.path must not be empty")

        root = Path(self.root).resolve()
        relative = Path(raw)
        if relative.is_absolute():
            try:
                relative = relative.resolve().relative_to(root)
            except ValueError as exc:
                raise ValueError(
                    f"degradation.path must be under {root}: {raw}"
                ) from exc

        if not relative.parts or any(part in ("", ".", "..") for part in relative.parts):
            raise ValueError(f"invalid degradation.path: {raw}")

        target = (root / relative).resolve()
        if target == root or not target.is_relative_to(root):
            raise ValueError(f"degradation.path escapes {root}: {raw}")
        return target

    def _values_to_write(self) -> dict[str, str]:
        values: dict[str, str] = {}
        if self.config.cpu_weight is not None:
            weight = int(self.config.cpu_weight)
            if not 1 <= weight <= 10000:
                raise ValueError("cpu_weight must be between 1 and 10000")
            values["cpu.weight"] = str(weight)

        if self.config.cpu_max is not None:
            values["cpu.max"] = self._validate_cpu_max(self.config.cpu_max)

        if not values:
            raise ValueError("degradation requires cpu_weight or cpu_max")
        return values

    @staticmethod
    def _validate_cpu_max(value: str) -> str:
        parts = value.split()
        if len(parts) != 2:
            raise ValueError("cpu_max must be '<quota> <period>' or 'max <period>'")

        quota, period = parts
        if quota != "max":
            try:
                quota_value = int(quota)
            except ValueError as exc:
                raise ValueError("cpu_max quota must be a positive integer or 'max'") from exc
            if quota_value <= 0:
                raise ValueError("cpu_max quota must be a positive integer or 'max'")

        try:
            period_value = int(period)
        except ValueError as exc:
            raise ValueError("cpu_max period must be a positive integer") from exc
        if period_value <= 0:
            raise ValueError("cpu_max period must be a positive integer")

        return f"{quota} {period_value}"
