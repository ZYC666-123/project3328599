# SPDX-License-Identifier: Apache-2.0
"""Data types shared by observer, router, backend and CLI."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from enum import Enum

DEFAULT_POLICY = "default"


class ErrorCode(str, Enum):
    NOT_SUPPORTED = "E_NOT_SUPPORTED"
    LOAD_FAIL = "E_LOAD_FAIL"
    BUSY = "E_BUSY"
    PARAM = "E_PARAM"
    UNKNOWN = "E_UNKNOWN"


@dataclass(frozen=True)
class PolicyInfo:
    name: str
    version: str = "1.0"
    switch_cost_ms: int = 0
    params_schema: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "version": self.version,
            "switch_cost_ms": self.switch_cost_ms,
            "params_schema": self.params_schema,
        }


@dataclass(frozen=True)
class ApplyResult:
    ok: bool
    ops: str | None = None
    switch_ms: int | None = None
    state: str | None = None
    error: dict | None = None

    @classmethod
    def success(cls, ops: str, switch_ms: int, state: str = "enabled") -> "ApplyResult":
        return cls(ok=True, ops=ops, switch_ms=switch_ms, state=state)

    @classmethod
    def failure(cls, code: str | ErrorCode, message: str) -> "ApplyResult":
        value = code.value if isinstance(code, ErrorCode) else str(code)
        return cls(ok=False, error={"code": value, "message": message})


@dataclass(frozen=True)
class Status:
    state: str = "disabled"
    ops: str | None = None
    uptime_ms: int = 0
    fallback: bool = False

    @property
    def switching(self) -> bool:
        return self.state in ("enabling", "disabling")

    @classmethod
    def from_dict(cls, data: dict) -> "Status":
        state = data.get("state", "disabled")
        if not isinstance(state, str) or state not in (
            "disabled",
            "enabling",
            "enabled",
            "disabling",
        ):
            raise ValueError(f"state must be a valid status value, got {state!r}")
        ops = data.get("ops")
        if ops is not None and not isinstance(ops, str):
            raise ValueError(f"ops must be a string or null, got {ops!r}")
        uptime_ms = data.get("uptime_ms", 0)
        if (
            isinstance(uptime_ms, bool)
            or not isinstance(uptime_ms, int)
            or uptime_ms < 0
        ):
            raise ValueError(f"uptime_ms must be an integer >= 0, got {uptime_ms!r}")
        fallback = data.get("fallback", False)
        if not isinstance(fallback, bool):
            raise ValueError(f"fallback must be a boolean, got {fallback!r}")
        return cls(
            state=state,
            ops=ops,
            uptime_ms=uptime_ms,
            fallback=fallback,
        )


_OBSERVATION_FIELDS = (
    "ts",
    "window_ms",
    "util",
    "nr_running",
    "runq_p99_us",
    "wakeup_rate",
    "ctx_switch_rate",
    "psi_cpu_some",
    "psi_io_some",
)


@dataclass(frozen=True)
class Observation:
    ts: int
    window_ms: int = 1000
    util: float = 0.0
    nr_running: float = 0.0
    runq_p99_us: float = 0.0
    wakeup_rate: float = 0.0
    ctx_switch_rate: float = 0.0
    psi_cpu_some: float = 0.0
    psi_io_some: float = 0.0
    runq_samples: int | None = None
    cgroups: tuple[dict, ...] = ()

    def __post_init__(self) -> None:
        for name in _OBSERVATION_FIELDS[2:]:
            value = getattr(self, name)
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or (isinstance(value, float) and not math.isfinite(value))
            ):
                raise ValueError(f"{name} must be a finite number")
        if self.runq_samples is not None and (
            isinstance(self.runq_samples, bool)
            or not isinstance(self.runq_samples, int)
            or self.runq_samples < 0
        ):
            raise ValueError("runq_samples must be a non-negative integer or None")

    @classmethod
    def from_dict(cls, data: dict) -> "Observation":
        missing = [name for name in _OBSERVATION_FIELDS if name not in data]
        if missing:
            raise ValueError(f"observation missing fields: {', '.join(missing)}")
        runq_samples = data.get("runq_samples")
        return cls(
            ts=int(data["ts"]),
            window_ms=int(data["window_ms"]),
            util=float(data["util"]),
            nr_running=float(data["nr_running"]),
            runq_p99_us=float(data["runq_p99_us"]),
            wakeup_rate=float(data["wakeup_rate"]),
            ctx_switch_rate=float(data["ctx_switch_rate"]),
            psi_cpu_some=float(data["psi_cpu_some"]),
            psi_io_some=float(data["psi_io_some"]),
            runq_samples=None if runq_samples is None else int(runq_samples),
            cgroups=tuple(data.get("cgroups") or ()),
        )

    def to_dict(self, include_cgroups: bool = False) -> dict:
        data = {
            "ts": self.ts,
            "window_ms": self.window_ms,
            "util": self.util,
            "nr_running": self.nr_running,
            "runq_p99_us": self.runq_p99_us,
            "wakeup_rate": self.wakeup_rate,
            "ctx_switch_rate": self.ctx_switch_rate,
            "psi_cpu_some": self.psi_cpu_some,
            "psi_io_some": self.psi_io_some,
        }
        if self.runq_samples is not None:
            data["runq_samples"] = self.runq_samples
        if include_cgroups:
            data["cgroups"] = list(self.cgroups)
        return data
