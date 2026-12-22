# SPDX-License-Identifier: Apache-2.0
"""Profile loading and object construction."""

from __future__ import annotations

from pathlib import Path

import yaml

from .backend import HttpBackend, MockBackend, SchedulerBackend
from .cgroup import (
    CgroupActionConfig,
    CgroupActuator,
    CgroupConfig,
    CgroupDegradation,
    DegradationController,
    NoopDegradation,
)
from .observer import JsonlObserver, Observer, SimulatedObserver
from .router import Router, RouterConfig
from .scope import cpuset_cpu_count
from .verification import VerificationConfig


def load_profile(path: str | Path) -> dict:
    with open(path, encoding="utf-8") as handle:
        data = yaml.safe_load(handle) or {}
    if not isinstance(data, dict):
        raise ValueError(f"profile must be a mapping: {path}")
    return data


def backend_from_profile(profile: dict) -> SchedulerBackend:
    config = profile.get("backend") or {}
    kind = config.get("kind", "mock")
    if kind == "mock":
        return MockBackend(
            switch_ms=int(config.get("mock_switch_ms", 0)),
            supported=bool(config.get("mock_supported", True)),
        )
    address = config.get("address")
    if not address:
        raise ValueError(f"backend kind={kind} requires an address")
    return HttpBackend(str(address), timeout=float(config.get("timeout_s", 5.0)))


def observer_from_profile(profile: dict) -> Observer:
    config = profile.get("observer") or {}
    kind = config.get("kind", "simulated")
    if kind == "simulated":
        return SimulatedObserver(seed=int(config.get("seed", 7)))
    if kind == "jsonl":
        path = config.get("path")
        if not path:
            raise ValueError("jsonl observer requires observer.path")
        return JsonlObserver(str(path))
    raise ValueError(f"unknown observer kind: {kind}")


def router_config_from_profile(profile: dict) -> RouterConfig:
    return RouterConfig.from_dict(profile.get("router"))


def router_from_profile(profile: dict) -> Router:
    return Router(
        router_config_from_profile(profile),
        effective_cpus=cpuset_cpu_count(profile.get("cpuset")),
    )


def degradation_from_profile(profile: dict) -> DegradationController:
    config = CgroupConfig.from_dict(profile.get("degradation"))
    if not config.enabled:
        return NoopDegradation()
    return CgroupDegradation(config)


def verification_from_profile(profile: dict) -> VerificationConfig:
    return VerificationConfig.from_dict(profile.get("verification"))


def resource_control_from_profile(profile: dict) -> CgroupActuator:
    config = CgroupActionConfig.from_dict(profile.get("resource_control"))
    return CgroupActuator(config)


def decisions_path(profile: dict, override: str | None = None) -> Path:
    if override:
        return Path(override)
    return Path((profile.get("paths") or {}).get("decisions", "results/decisions.jsonl"))


def interval_ms(profile: dict) -> int:
    return int((profile.get("loop") or {}).get("interval_ms", 1000))
