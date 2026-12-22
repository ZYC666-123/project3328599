# SPDX-License-Identifier: Apache-2.0
"""Business-metric reward for learned policy selection.

The Observer's util/runq are scheduler outputs and can hide workload-level
regressions (e.g. mixed's Redis throughput). A's ``kernel/observer/workload_metrics``
joins the benchmark client's per-request measurements to Observer windows and
emits a parallel ``ace.workload.v1`` JSONL. This module turns two such records
(reference vs. candidate) into the fractional gain and a bandit reward in
``[-1, 1]``, mirroring the contract in ``kernel/observer/reward-metrics.md``.

Only ``decision_eligible=true`` and ``estimated=false`` windows may drive a
decision; missing, stale or estimated rows must be skipped, never zero-filled.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from typing import Iterable

SCHEMA = "ace.workload.v1"

# field -> ((source, scope), operations that emit it)
_FIELD_KINDS = {
    "throughput_req_s": (("verified_completions", "window"), ("GET", "SET", "HTTP")),
    "latency_p50_us": (("verified_completions", "window"), ("GET", "SET", "HTTP")),
    "latency_p99_us": (("verified_completions", "window"), ("GET", "SET", "HTTP")),
    "builds_per_s": (("make", "run"), ("BUILD",)),
}

# comparability keys beyond the shared schema/operation/scope/source.
_BUILD_COMPARE_KEYS = ("build_id", "jobs", "cpuset", "cpuset_cores", "profile")


def parse_metrics(lines: Iterable[str]) -> list[dict]:
    """Parse an ace.workload.v1 JSONL stream into records."""
    records: list[dict] = []
    for line in lines:
        if not line.strip():
            continue
        record = json.loads(line)
        if record.get("schema") != SCHEMA:
            raise ValueError("not an ace.workload.v1 record")
        records.append(record)
    return records


def index(records: Iterable[dict]) -> dict[tuple[str, int], dict]:
    """Align records by (operation, ts) so the loop can look up a window's metric.

    GET and SET are separate streams and may share a timestamp; keying by
    operation keeps them distinct.
    """
    return {
        (record.get("operation"), record.get("ts")): record for record in records
    }


def eligible(record: dict) -> bool:
    """A window may drive a decision only when explicitly eligible and not estimated."""
    return (
        record.get("schema") == SCHEMA
        and record.get("decision_eligible") is True
        and record.get("estimated") is False
    )


def gain(reference: dict, candidate: dict, field: str) -> float:
    """Fractional gain of ``candidate`` over ``reference``; positive is better.

    ``+0.05`` means 5% better, ``-0.04`` means 4% worse. Latency fields are
    inverted (lower is better) so the sign is uniform. Raises ValueError when the
    two records are not comparable or the denominator is not decision-eligible.
    """
    if field not in _FIELD_KINDS:
        raise ValueError(f"unsupported reward metric: {field}")
    expected, operations = _FIELD_KINDS[field]
    if (
        reference.get("schema") != SCHEMA
        or reference.get("operation") not in operations
        or (reference.get("source"), reference.get("scope")) != expected
    ):
        raise ValueError(f"invalid source for {field}")

    compare_keys = ["schema", "operation", "scope", "source"]
    if field == "builds_per_s":
        compare_keys += list(_BUILD_COMPARE_KEYS)
    else:
        compare_keys.append("series_id")
    if any(
        reference.get(key) is None or reference[key] != candidate.get(key)
        for key in compare_keys
    ):
        raise ValueError("incomparable results")

    for record in (reference, candidate):
        value = record.get(field)
        if (
            record.get("decision_eligible") is not True
            or record.get("estimated") is not False
            or type(value) not in (int, float)
            or not math.isfinite(value)
            or value <= 0
        ):
            raise ValueError("ineligible result or invalid denominator")

    delta = candidate[field] / reference[field] - 1.0
    return -delta if field.startswith("latency_") else delta


@dataclass(frozen=True)
class RewardResult:
    ok: bool
    score: float
    checks: tuple[dict, ...]


def reward(
    reference: dict,
    candidate: dict,
    fields: tuple[str, ...],
    max_regression_pct: float = 15.0,
) -> RewardResult:
    """Bandit reward over ``fields``; ``ok`` means no field regressed beyond the threshold.

    ``score`` is the worst gain normalized by ``max_regression_pct`` into ``[-1, 1]``,
    the same scale the loop already uses for graded rewards.
    """
    if not fields:
        return RewardResult(ok=True, score=0.0, checks=())
    checks: list[dict] = []
    gains: list[float] = []
    threshold = max_regression_pct / 100.0
    for field in fields:
        value = gain(reference, candidate, field)
        gains.append(value)
        checks.append(
            {
                "metric": field,
                "gain_pct": round(value * 100, 3),
                "ok": value >= -threshold,
            }
        )
    ok = all(check["ok"] for check in checks)
    scale = max(0.01, threshold)
    score = min(gains) / scale
    score = max(-1.0, min(1.0, round(score, 3)))
    return RewardResult(ok=ok, score=score, checks=tuple(checks))


def fields_for_class(load_class: str) -> tuple[str, ...]:
    """Business fields that express the objective of a load class."""
    if load_class == "latency":
        return ("latency_p99_us", "latency_p50_us")
    if load_class == "throughput":
        return ("builds_per_s",)
    if load_class == "mixed":
        return ("throughput_req_s", "latency_p99_us")
    return ()
