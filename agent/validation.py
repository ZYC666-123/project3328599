# SPDX-License-Identifier: Apache-2.0
"""Strict JSONL validation for the observation and decision contracts."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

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

_DECISION_FIELDS = (
    "ts",
    "trigger",
    "load_class_from",
    "load_class_to",
    "policy_from",
    "policy_to",
    "reason",
    "confidence",
    "confirm_windows",
    "dwell_ms",
    "apply",
    "fallback",
    "degraded",
    "features",
)

_LOAD_CLASSES = {"idle", "latency", "throughput", "mixed"}
_TRIGGERS = {"router", "fallback", "degraded", "manual", "rollback"}
_POLICY_SOURCES = {"rule", "learning"}


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_finite_number(value: Any) -> bool:
    return _is_number(value) and (isinstance(value, int) or math.isfinite(value))


def _append(errors: list[dict], line: int, message: str, limit: int) -> bool:
    if len(errors) >= limit:
        return False
    errors.append({"line": line, "error": message})
    return True


def _missing_fields(data: dict, fields: tuple[str, ...]) -> list[str]:
    return [name for name in fields if name not in data]


def validate_observation_dict(data: Any) -> list[str]:
    """Validate one observation object against docs/interface.md §2."""
    if not isinstance(data, dict):
        return ["record is not a JSON object"]

    errors: list[str] = []
    for name in _missing_fields(data, _OBSERVATION_FIELDS):
        errors.append(f"missing field: {name}")

    if "ts" in data and not _is_int(data["ts"]):
        errors.append("ts must be an integer")
    if "window_ms" in data:
        if not _is_int(data["window_ms"]):
            errors.append("window_ms must be an integer")
        elif data["window_ms"] <= 0:
            errors.append("window_ms must be a positive integer")

    if "runq_samples" in data and data["runq_samples"] is not None:
        samples = data["runq_samples"]
        if not _is_int(samples) or samples < 0:
            errors.append("runq_samples must be null or a non-negative integer")

    for name in ("nr_running", "runq_p99_us", "wakeup_rate", "ctx_switch_rate"):
        if name in data:
            value = data[name]
            if not _is_number(value):
                errors.append(f"{name} must be a number")
            elif not _is_finite_number(value):
                errors.append(f"{name} must be finite")
            elif value < 0:
                errors.append(f"{name} must be >= 0")

    for name in ("util", "psi_cpu_some", "psi_io_some"):
        if name in data:
            value = data[name]
            if not _is_number(value):
                errors.append(f"{name} must be a number")
            elif not _is_finite_number(value):
                errors.append(f"{name} must be finite")
            elif not 0.0 <= value <= 1.0:
                errors.append(f"{name} must be within [0, 1]")

    if "cgroups" in data:
        cgroups = data["cgroups"]
        if not isinstance(cgroups, list):
            errors.append("cgroups must be an array")
        else:
            for index, item in enumerate(cgroups):
                prefix = f"cgroups[{index}]"
                if not isinstance(item, dict):
                    errors.append(f"{prefix} must be an object")
                    continue
                for name in ("name", "weight", "usage_us"):
                    if name not in item:
                        errors.append(f"{prefix} missing field: {name}")
                if "name" in item and not isinstance(item["name"], str):
                    errors.append(f"{prefix}.name must be a string")
                if "weight" in item:
                    weight = item["weight"]
                    if not _is_int(weight) or not 1 <= weight <= 10000:
                        errors.append(f"{prefix}.weight must be an integer in [1, 10000]")
                if "usage_us" in item:
                    usage = item["usage_us"]
                    if not _is_int(usage) or usage < 0:
                        errors.append(f"{prefix}.usage_us must be an integer >= 0")

    for name in ("psi_cpu_available", "psi_io_available"):
        if name in data and not isinstance(data[name], bool):
            errors.append(f"{name} must be a boolean")
    for value_name, flag_name in (
        ("psi_cpu_some", "psi_cpu_available"),
        ("psi_io_some", "psi_io_available"),
    ):
        if data.get(flag_name) is False and value_name in data:
            value = data[value_name]
            if _is_number(value) and value != 0:
                errors.append(f"{value_name} must be 0 when {flag_name} is false")

    local_cpu_fields = (
        "cpuset_count",
        "cpu_util_max",
        "cpu_util_p95",
        "busy_cpu_count",
    )
    present_local = [name for name in local_cpu_fields if name in data]
    if present_local and len(present_local) != len(local_cpu_fields):
        missing_local = [name for name in local_cpu_fields if name not in data]
        errors.append(
            "local CPU fields must appear as a group; missing: "
            + ", ".join(missing_local)
        )
    if "cpuset_count" in data:
        count = data["cpuset_count"]
        if not _is_int(count) or count < 1:
            errors.append("cpuset_count must be an integer >= 1")
    for name in ("cpu_util_max", "cpu_util_p95"):
        if name in data:
            value = data[name]
            if not _is_number(value):
                errors.append(f"{name} must be a number")
            elif not _is_finite_number(value):
                errors.append(f"{name} must be finite")
            elif not 0.0 <= value <= 1.0:
                errors.append(f"{name} must be within [0, 1]")
    if (
        _is_finite_number(data.get("cpu_util_max"))
        and _is_finite_number(data.get("cpu_util_p95"))
        and data["cpu_util_p95"] > data["cpu_util_max"]
    ):
        errors.append("cpu_util_p95 must be <= cpu_util_max")
    if "busy_cpu_count" in data:
        busy = data["busy_cpu_count"]
        if not _is_int(busy) or busy < 0:
            errors.append("busy_cpu_count must be an integer >= 0")
        elif _is_int(data.get("cpuset_count")) and busy > data["cpuset_count"]:
            errors.append("busy_cpu_count must be <= cpuset_count")

    return errors


def _validate_apply(apply: Any) -> list[str]:
    if not isinstance(apply, dict):
        return ["apply must be an object"]
    errors: list[str] = []
    if "ok" not in apply or not isinstance(apply["ok"], bool):
        errors.append("apply.ok must be a boolean")
    if "noop" in apply and not isinstance(apply["noop"], bool):
        errors.append("apply.noop must be a boolean")
    if "switch_ms" in apply and apply["switch_ms"] is not None:
        switch_ms = apply["switch_ms"]
        if not _is_int(switch_ms) or switch_ms < 0:
            errors.append("apply.switch_ms must be null or an integer >= 0")
    if "error" in apply and apply["error"] is not None:
        error = apply["error"]
        if not isinstance(error, dict):
            errors.append("apply.error must be null or an object")
        else:
            if "code" in error and not isinstance(error["code"], str):
                errors.append("apply.error.code must be a string")
            if "message" in error and not isinstance(error["message"], str):
                errors.append("apply.error.message must be a string")
    return errors


def _validate_degradation(degradation: Any) -> list[str]:
    if not isinstance(degradation, dict):
        return ["degradation must be an object"]
    errors: list[str] = []
    if "ok" not in degradation or not isinstance(degradation["ok"], bool):
        errors.append("degradation.ok must be a boolean")
    if "applied" in degradation and not isinstance(degradation["applied"], bool):
        errors.append("degradation.applied must be a boolean")
    if "reason" in degradation and not isinstance(degradation["reason"], str):
        errors.append("degradation.reason must be a string")
    if "error" in degradation and not isinstance(degradation["error"], str):
        errors.append("degradation.error must be a string")
    if "path" in degradation and not isinstance(degradation["path"], str):
        errors.append("degradation.path must be a string")
    if "writes" in degradation:
        writes = degradation["writes"]
        if not isinstance(writes, dict):
            errors.append("degradation.writes must be an object")
        else:
            for name, value in writes.items():
                if not isinstance(value, str):
                    errors.append(f"degradation.writes.{name} must be a string")
    return errors


def _validate_verification(verification: Any) -> list[str]:
    if not isinstance(verification, dict):
        return ["verification must be an object"]
    errors: list[str] = []
    if "ok" not in verification or not isinstance(verification["ok"], bool):
        errors.append("verification.ok must be a boolean")
    if "reason" in verification and not isinstance(verification["reason"], str):
        errors.append("verification.reason must be a string")
    if "score" in verification:
        score = verification["score"]
        if not _is_number(score) or not -1.0 <= float(score) <= 1.0:
            errors.append("verification.score must be a number in [-1, 1]")
    checks = verification.get("checks")
    if not isinstance(checks, list) or not checks:
        errors.append("verification.checks must be a non-empty array")
        return errors
    for index, check in enumerate(checks):
        prefix = f"verification.checks[{index}]"
        if not isinstance(check, dict):
            errors.append(f"{prefix} must be an object")
            continue
        if not isinstance(check.get("metric"), str):
            errors.append(f"{prefix}.metric must be a string")
        for name in ("baseline", "observed", "threshold"):
            if not _is_number(check.get(name)):
                errors.append(f"{prefix}.{name} must be a number")
        if not isinstance(check.get("ok"), bool):
            errors.append(f"{prefix}.ok must be a boolean")
    return errors


def validate_decision_dict(data: Any) -> list[str]:
    """Validate one decision record against docs/interface.md §3."""
    if not isinstance(data, dict):
        return ["record is not a JSON object"]

    errors: list[str] = []
    for name in _missing_fields(data, _DECISION_FIELDS):
        errors.append(f"missing field: {name}")

    trigger = data.get("trigger")
    if "trigger" in data and trigger not in _TRIGGERS:
        errors.append(f"trigger must be one of {sorted(_TRIGGERS)}")

    if "ts" in data and not _is_int(data["ts"]):
        errors.append("ts must be an integer")

    from_class = data.get("load_class_from")
    if "load_class_from" in data and from_class not in _LOAD_CLASSES:
        errors.append(f"load_class_from must be one of {sorted(_LOAD_CLASSES)}")

    to_class = data.get("load_class_to")
    if to_class is not None and to_class not in _LOAD_CLASSES:
        errors.append(f"load_class_to must be null or one of {sorted(_LOAD_CLASSES)}")

    if "policy_from" in data and data["policy_from"] is not None:
        if not isinstance(data["policy_from"], str):
            errors.append("policy_from must be null or a string")
    if "policy_to" in data and data["policy_to"] is not None:
        if not isinstance(data["policy_to"], str):
            errors.append("policy_to must be null or a string")

    if "reason" in data and not isinstance(data["reason"], str):
        errors.append("reason must be a string")

    if "policy_source" in data and data["policy_source"] not in _POLICY_SOURCES:
        errors.append(f"policy_source must be one of {sorted(_POLICY_SOURCES)}")

    if "learning_context" in data and data["learning_context"] is not None:
        if not isinstance(data["learning_context"], str):
            errors.append("learning_context must be null or a string")

    if "confidence" in data and data["confidence"] is not None:
        confidence = data["confidence"]
        if not _is_number(confidence):
            errors.append("confidence must be null or a number")
        elif not 0.0 <= confidence <= 1.0:
            errors.append("confidence must be within [0, 1]")

    if "confirm_windows" in data and data["confirm_windows"] is not None:
        windows = data["confirm_windows"]
        if not _is_int(windows) or windows < 1:
            errors.append("confirm_windows must be null or an integer >= 1")

    if "dwell_ms" in data and data["dwell_ms"] is not None:
        dwell = data["dwell_ms"]
        if not _is_int(dwell) or dwell < 0:
            errors.append("dwell_ms must be null or an integer >= 0")

    if "apply" in data and data["apply"] is not None:
        errors.extend(_validate_apply(data["apply"]))

    if "fallback" in data and not isinstance(data["fallback"], bool):
        errors.append("fallback must be a boolean")
    if "degraded" in data and not isinstance(data["degraded"], bool):
        errors.append("degraded must be a boolean")

    features = data.get("features")
    if "features" in data:
        if not isinstance(features, dict):
            errors.append("features must be an object")
        else:
            errors.extend(f"features: {message}" for message in validate_observation_dict(features))
            if _is_int(data.get("ts")) and _is_int(features.get("ts")):
                if data["ts"] != features["ts"]:
                    errors.append("features.ts must equal record ts")

    if trigger in ("router", "manual"):
        if data.get("policy_to") is None:
            errors.append(f"{trigger} record must set policy_to")
        if not isinstance(data.get("apply"), dict):
            errors.append(f"{trigger} record must set apply")
        if data.get("degraded") is True:
            errors.append(f"{trigger} record must not set degraded=true")

    if trigger == "rollback":
        if not isinstance(data.get("apply"), dict):
            errors.append("rollback record must set apply")
        if data.get("degraded") is True:
            errors.append("rollback record must not set degraded=true")
        if "verification" not in data:
            errors.append("rollback record must set verification")
        else:
            errors.extend(_validate_verification(data["verification"]))

    if trigger in ("fallback", "degraded"):
        if data.get("degraded") is not True:
            errors.append(f"{trigger} record must set degraded=true")
        if "degradation" not in data:
            errors.append(f"{trigger} record must set degradation")
        else:
            errors.extend(_validate_degradation(data["degradation"]))

    return errors


def _validate_file(
    path: str | Path,
    kind: str,
    validator,
    error_limit: int,
    monotonic: str,
) -> dict:
    errors: list[dict] = []
    records = 0
    previous_ts: int | None = None
    truncated = False

    with open(path, encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, start=1):
            if not line.strip():
                continue
            records += 1
            try:
                data = json.loads(line)
            except json.JSONDecodeError as exc:
                if not _append(errors, line_number, f"invalid JSON: {exc}", error_limit):
                    truncated = True
                continue

            for message in validator(data):
                if not _append(errors, line_number, message, error_limit):
                    truncated = True

            if isinstance(data, dict) and _is_int(data.get("ts")):
                ts = data["ts"]
                if previous_ts is not None:
                    if monotonic == "strict" and ts <= previous_ts:
                        if not _append(
                            errors,
                            line_number,
                            f"ts must be strictly increasing (previous={previous_ts})",
                            error_limit,
                        ):
                            truncated = True
                    elif monotonic == "nondecreasing" and ts < previous_ts:
                        if not _append(
                            errors,
                            line_number,
                            f"ts must be non-decreasing (previous={previous_ts})",
                            error_limit,
                        ):
                            truncated = True
                previous_ts = ts

    if records == 0:
        if not _append(errors, 0, "file contains no records", error_limit):
            truncated = True

    return {
        "kind": kind,
        "path": str(path),
        "records": records,
        "errors": errors,
        "truncated": truncated,
    }


def validate_observations(
    path: str | Path,
    error_limit: int = 100,
    *,
    require_cgroups: bool = False,
    cgroup_name: str | None = None,
) -> dict:
    counts = {"present": 0, "matched": 0}

    def _validator(data) -> list[str]:
        errors = validate_observation_dict(data)
        if not isinstance(data, dict):
            return errors
        cgroups = data.get("cgroups")
        present = isinstance(cgroups, list) and bool(cgroups)
        matched = present and cgroup_name is not None and any(
            isinstance(item, dict) and item.get("name") == cgroup_name
            for item in cgroups
        )
        if present:
            counts["present"] += 1
        if matched:
            counts["matched"] += 1
        gate = require_cgroups or cgroup_name is not None
        if gate and not present:
            errors.append("cgroups must contain at least one workload cgroup")
        elif gate and cgroup_name is not None and not matched:
            errors.append(f"cgroups missing workload cgroup '{cgroup_name}'")
        return errors

    result = _validate_file(
        path,
        "observations",
        _validator,
        error_limit,
        monotonic="strict",
    )
    result["cgroups_present"] = counts["present"]
    if cgroup_name is not None:
        result["cgroups_matched"] = counts["matched"]
    return result


def validate_decisions(path: str | Path, error_limit: int = 100) -> dict:
    return _validate_file(
        path,
        "decisions",
        validate_decision_dict,
        error_limit,
        monotonic="nondecreasing",
    )
