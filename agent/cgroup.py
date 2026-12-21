# SPDX-License-Identifier: Apache-2.0
"""Cgroup v2 actions: bounded writes for degradation and explicit tools."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


def resolve_cgroup_target(root: Path, raw: str, *, label: str) -> tuple[Path, str]:
    """Resolve a cgroup path under root and return (absolute target, relative path).

    Absolute paths are accepted only when they are already under root. The
    caller is responsible for checking that the target is an existing cgroup.
    """
    raw = str(raw).strip()
    if not raw:
        raise ValueError(f"{label} must not be empty")

    root = Path(root).resolve()
    relative = Path(raw)
    if relative.is_absolute():
        try:
            relative = relative.resolve().relative_to(root)
        except ValueError as exc:
            raise ValueError(f"{label} must be under {root}: {raw}") from exc

    if not relative.parts or any(part in ("", ".", "..") for part in relative.parts):
        raise ValueError(f"invalid {label}: {raw}")

    target = (root / relative).resolve()
    if target == root or not target.is_relative_to(root):
        raise ValueError(f"{label} escapes {root}: {raw}")
    return target, relative.as_posix()


def build_cgroup_values(
    cpu_weight: int | None,
    cpu_max: str | None,
    *,
    empty_message: str,
) -> dict[str, str]:
    values: dict[str, str] = {}
    if cpu_weight is not None:
        weight = int(cpu_weight)
        if not 1 <= weight <= 10000:
            raise ValueError("cpu_weight must be between 1 and 10000")
        values["cpu.weight"] = str(weight)

    if cpu_max is not None:
        values["cpu.max"] = validate_cpu_max(cpu_max)

    if not values:
        raise ValueError(empty_message)
    return values


def validate_cpu_max(value: str) -> str:
    parts = str(value).split()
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


@dataclass(frozen=True)
class CgroupActionConfig:
    enabled: bool = False
    root: Path = Path("/sys/fs/cgroup")
    allowed_paths: frozenset[str] = frozenset()

    @classmethod
    def from_dict(cls, data: dict | None) -> "CgroupActionConfig":
        values = data or {}
        raw_paths = values.get("allowed_paths") or []
        if isinstance(raw_paths, str):
            raw_paths = [raw_paths]
        elif not isinstance(raw_paths, (list, tuple, set, frozenset)):
            raw_paths = []
        allowed = frozenset(
            str(item).strip() for item in raw_paths if str(item).strip()
        )
        return cls(
            enabled=bool(values.get("enabled", False)),
            root=Path(str(values.get("root") or "/sys/fs/cgroup")),
            allowed_paths=allowed,
        )


@dataclass(frozen=True)
class CgroupActuator:
    """Write cpu.weight/cpu.max to existing cgroups on an explicit allowlist."""

    config: CgroupActionConfig = CgroupActionConfig()

    @property
    def enabled(self) -> bool:
        return self.config.enabled

    def apply(
        self,
        path: str,
        cpu_weight: int | None = None,
        cpu_max: str | None = None,
        *,
        label: str = "resource_control.path",
    ) -> dict:
        raw_path = str(path or "").strip()
        if not self.config.enabled:
            return {
                "ok": True,
                "applied": False,
                "path": raw_path,
                "reason": "disabled",
            }

        try:
            target, relative = resolve_cgroup_target(
                self.config.root, raw_path, label=label
            )
            if not self.config.allowed_paths or (
                relative not in self.config.allowed_paths
                and str(target) not in self.config.allowed_paths
            ):
                raise ValueError(
                    "cgroup path is not in resource_control.allowed_paths: "
                    f"{raw_path}"
                )
            values = build_cgroup_values(
                cpu_weight,
                cpu_max,
                empty_message="resource action requires cpu_weight or cpu_max",
            )
        except (OSError, RuntimeError, ValueError) as exc:
            return {
                "ok": False,
                "applied": False,
                "path": raw_path,
                "error": str(exc),
            }

        if not target.is_dir():
            return {
                "ok": False,
                "applied": False,
                "path": str(target),
                "error": f"cgroup target not found: {target}",
            }

        missing = [name for name in values if not (target / name).exists()]
        if missing:
            return {
                "ok": False,
                "applied": False,
                "path": str(target),
                "error": "cgroup control not found: " + ", ".join(missing),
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
        ...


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
        actuator = CgroupActuator(
            CgroupActionConfig(
                enabled=self.config.enabled,
                root=self.root,
                allowed_paths=frozenset({self.config.path.strip()}),
            )
        )
        return actuator.apply(
            self.config.path,
            self.config.cpu_weight,
            self.config.cpu_max,
            label="degradation.path",
        )
