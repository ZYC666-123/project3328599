# SPDX-License-Identifier: Apache-2.0
"""Workload-scope utilization derived from managed cgroup usage.

Interface v0.8 §2.1: ``util`` stays host-wide; workload utilization is computed
from ``cgroups[].usage_us`` and the workload's effective CPU count. Missing
measurements return ``None`` and must not be treated as zero. Disabled by
default until A provides cgroup data (interface §2.1).
"""

from __future__ import annotations

from dataclasses import dataclass

from .models import Observation


def cpuset_cpu_count(cpuset: str | None) -> int | None:
    """Count CPUs in a cpuset spec such as "0-15" or "0-7,16-23"."""
    if not cpuset:
        return None
    count = 0
    for part in str(cpuset).split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            bounds = part.split("-", 1)
            try:
                lo, hi = int(bounds[0]), int(bounds[1])
            except ValueError:
                return None
            if hi < lo:
                return None
            count += hi - lo + 1
        else:
            try:
                int(part)
            except ValueError:
                return None
            count += 1
    return count or None


@dataclass(frozen=True)
class WorkloadScopeConfig:
    enabled: bool = False
    cgroup_name: str | None = None

    @classmethod
    def from_dict(cls, data: dict | None) -> "WorkloadScopeConfig":
        data = data or {}
        name = data.get("cgroup_name")
        return cls(
            enabled=bool(data.get("enabled", False)),
            cgroup_name=str(name) if name else None,
        )


def _select_cgroup(
    cgroups: tuple[dict, ...], cgroup_name: str | None
) -> dict | None:
    if cgroup_name is not None:
        for item in cgroups:
            if isinstance(item, dict) and item.get("name") == cgroup_name:
                return item
        return None
    if len(cgroups) == 1 and isinstance(cgroups[0], dict):
        return cgroups[0]
    return None


def workload_util(
    observation: Observation,
    *,
    effective_cpus: int | None,
    cgroup_name: str | None = None,
) -> float | None:
    """Return workload utilization in [0, 1], or None when unmeasurable.

    Unmeasurable covers: empty cgroups, no matching/unique cgroup, missing or
    invalid usage_us, non-positive effective_cpus, non-positive window_ms.
    """
    if effective_cpus is None or effective_cpus <= 0:
        return None
    if observation.window_ms <= 0:
        return None
    group = _select_cgroup(observation.cgroups, cgroup_name)
    if group is None:
        return None
    usage_us = group.get("usage_us")
    if isinstance(usage_us, bool) or not isinstance(usage_us, (int, float)):
        return None
    if usage_us < 0:
        return None
    util = float(usage_us) / (observation.window_ms * 1000.0 * effective_cpus)
    return max(0.0, min(1.0, util))
