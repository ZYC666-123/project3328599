# SPDX-License-Identifier: Apache-2.0
"""Contract validators for observation and decision JSONL."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from agent.validation import (
    validate_decision_dict,
    validate_decisions,
    validate_observation_dict,
    validate_observations,
)


def observation(ts: int = 1_796_000_000_000, **overrides) -> dict:
    data = {
        "ts": ts,
        "window_ms": 1000,
        "util": 0.72,
        "nr_running": 3.1,
        "runq_p99_us": 820,
        "wakeup_rate": 1200,
        "ctx_switch_rate": 9800,
        "psi_cpu_some": 0.34,
        "psi_io_some": 0.05,
    }
    data.update(overrides)
    return data


def router_decision(ts: int = 1_796_000_000_000, **overrides) -> dict:
    data = {
        "ts": ts,
        "trigger": "router",
        "load_class_from": "latency",
        "load_class_to": "throughput",
        "policy_from": "scx_lavd",
        "policy_to": "scx_rusty",
        "reason": "util=0.91 nr_running=6.3",
        "confidence": 0.87,
        "confirm_windows": 2,
        "dwell_ms": 3200,
        "apply": {"ok": True, "switch_ms": 312},
        "fallback": False,
        "degraded": False,
        "features": observation(ts=ts),
    }
    data.update(overrides)
    return data


def fallback_decision(ts: int = 1_796_000_000_000, **overrides) -> dict:
    data = {
        "ts": ts,
        "trigger": "fallback",
        "load_class_from": "latency",
        "load_class_to": None,
        "policy_from": "scx_lavd",
        "policy_to": None,
        "reason": "watchdog fallback",
        "confidence": None,
        "confirm_windows": None,
        "dwell_ms": None,
        "apply": None,
        "fallback": True,
        "degraded": True,
        "degradation": {"ok": True, "applied": False, "reason": "disabled"},
        "features": observation(ts=ts),
    }
    data.update(overrides)
    return data


def rollback_decision(ts: int = 1_796_000_000_000, **overrides) -> dict:
    data = router_decision(
        ts=ts,
        trigger="rollback",
        load_class_from="latency",
        load_class_to="mixed",
        policy_from="scx_lavd",
        policy_to="scx_simple",
        reason="runq_p99_us regressed",
        confidence=None,
        confirm_windows=None,
        dwell_ms=None,
        apply={"ok": True, "switch_ms": 0},
        verification={
            "ok": False,
            "reason": "runq_p99_us regressed",
            "checks": [
                {
                    "metric": "runq_p99_us",
                    "baseline": 3000,
                    "observed": 5000,
                    "threshold": 3450,
                    "ok": False,
                }
            ],
        },
    )
    data.update(overrides)
    return data


class TestObservationValidation(unittest.TestCase):
    def test_valid_observation(self) -> None:
        self.assertEqual(validate_observation_dict(observation()), [])

    def test_missing_field(self) -> None:
        data = observation()
        del data["window_ms"]
        self.assertIn("missing field: window_ms", validate_observation_dict(data))

    def test_ranges_and_window(self) -> None:
        errors = validate_observation_dict(
            observation(
                window_ms=0,
                util=1.2,
                psi_cpu_some=-0.1,
                wakeup_rate=-1,
            )
        )
        self.assertIn("window_ms must be a positive integer", errors)
        self.assertIn("util must be within [0, 1]", errors)
        self.assertIn("psi_cpu_some must be within [0, 1]", errors)
        self.assertIn("wakeup_rate must be >= 0", errors)

    def test_measured_window_is_accepted(self) -> None:
        for window_ms in (999, 1000, 1001, 1003):
            self.assertEqual(
                validate_observation_dict(observation(window_ms=window_ms)), []
            )

    def test_runq_samples_matches_observer_semantics(self) -> None:
        self.assertEqual(validate_observation_dict(observation(runq_samples=0)), [])
        self.assertEqual(validate_observation_dict(observation(runq_samples=240)), [])
        self.assertEqual(validate_observation_dict(observation(runq_samples=None)), [])
        for invalid in (-1, 1.5, "240", True):
            self.assertIn(
                "runq_samples must be null or a non-negative integer",
                validate_observation_dict(observation(runq_samples=invalid)),
            )

    def test_non_finite_numbers_are_rejected(self) -> None:
        errors = validate_observation_dict(
            observation(
                util=float("nan"),
                nr_running=float("inf"),
                runq_p99_us=float("nan"),
                psi_io_some=float("inf"),
            )
        )
        self.assertIn("util must be finite", errors)
        self.assertIn("nr_running must be finite", errors)
        self.assertIn("runq_p99_us must be finite", errors)
        self.assertIn("psi_io_some must be finite", errors)

    def test_cgroups(self) -> None:
        errors = validate_observation_dict(
            observation(
                cgroups=[
                    {"name": "web", "weight": 0, "usage_us": -1},
                    {"name": 1},
                ]
            )
        )
        self.assertIn("cgroups[0].weight must be an integer in [1, 10000]", errors)
        self.assertIn("cgroups[0].usage_us must be an integer >= 0", errors)
        self.assertIn("cgroups[1].name must be a string", errors)
        self.assertIn("cgroups[1] missing field: weight", errors)

    def test_ts_must_be_strictly_increasing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "observations.jsonl"
            path.write_text(
                json.dumps(observation(ts=2000)) + "\n"
                + json.dumps(observation(ts=2000)) + "\n",
                encoding="utf-8",
            )
            result = validate_observations(path)
            self.assertEqual(result["records"], 2)
            self.assertEqual(result["errors"][0]["line"], 2)
            self.assertIn("strictly increasing", result["errors"][0]["error"])

    def test_invalid_json_and_empty_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad.jsonl"
            bad.write_text("{not-json}\n", encoding="utf-8")
            result = validate_observations(bad)
            self.assertEqual(result["records"], 1)
            self.assertIn("invalid JSON", result["errors"][0]["error"])

            empty = Path(tmp) / "empty.jsonl"
            empty.write_text("\n", encoding="utf-8")
            self.assertIn("no records", validate_observations(empty)["errors"][0]["error"])


class TestDecisionValidation(unittest.TestCase):
    def test_valid_router_decision(self) -> None:
        self.assertEqual(validate_decision_dict(router_decision()), [])

    def test_valid_v03_learning_and_noop_fields(self) -> None:
        data = router_decision(
            apply={"ok": True, "noop": True, "switch_ms": 0},
            policy_source="learning",
            learning_context="throughput/u9/n2/p3",
        )
        self.assertEqual(validate_decision_dict(data), [])

    def test_v03_learning_and_noop_field_types(self) -> None:
        data = router_decision(
            apply={"ok": True, "noop": "no", "switch_ms": 0},
            policy_source="bandit",
            learning_context=3,
        )
        errors = validate_decision_dict(data)
        self.assertIn("apply.noop must be a boolean", errors)
        self.assertIn(
            "policy_source must be one of ['learning', 'rule']",
            errors,
        )
        self.assertIn("learning_context must be null or a string", errors)

    def test_router_requires_policy_and_apply(self) -> None:
        errors = validate_decision_dict(router_decision(policy_to=None, apply=None))
        self.assertIn("router record must set policy_to", errors)
        self.assertIn("router record must set apply", errors)

    def test_valid_rollback_decision(self) -> None:
        self.assertEqual(validate_decision_dict(rollback_decision()), [])

    def test_verification_score_is_optional_and_bounded(self) -> None:
        data = rollback_decision()
        data["verification"]["score"] = 0.32
        self.assertEqual(validate_decision_dict(data), [])

        data["verification"]["score"] = 1.2
        self.assertIn(
            "verification.score must be a number in [-1, 1]",
            validate_decision_dict(data),
        )

    def test_rollback_requires_verification(self) -> None:
        data = rollback_decision()
        del data["verification"]
        self.assertIn(
            "rollback record must set verification",
            validate_decision_dict(data),
        )

        data = rollback_decision()
        data["verification"]["checks"] = []
        self.assertIn(
            "verification.checks must be a non-empty array",
            validate_decision_dict(data),
        )

    def test_valid_fallback_decision(self) -> None:
        self.assertEqual(validate_decision_dict(fallback_decision()), [])

    def test_fallback_requires_degradation(self) -> None:
        data = fallback_decision()
        del data["degradation"]
        self.assertIn(
            "fallback record must set degradation",
            validate_decision_dict(data),
        )

    def test_degradation_write_fields(self) -> None:
        data = fallback_decision(
            degradation={
                "ok": True,
                "applied": True,
                "path": 7,
                "writes": {"cpu.weight": 100, "cpu.max": "50000 100000"},
            }
        )
        errors = validate_decision_dict(data)
        self.assertIn("degradation.path must be a string", errors)
        self.assertIn("degradation.writes.cpu.weight must be a string", errors)

    def test_features_must_be_complete_and_match_ts(self) -> None:
        data = router_decision()
        del data["features"]["util"]
        errors = validate_decision_dict(data)
        self.assertIn("features: missing field: util", errors)

        data = router_decision()
        data["features"]["ts"] += 1
        self.assertIn(
            "features.ts must equal record ts",
            validate_decision_dict(data),
        )

    def test_decision_ts_must_be_nondecreasing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "decisions.jsonl"
            path.write_text(
                json.dumps(router_decision(ts=2000)) + "\n"
                + json.dumps(router_decision(ts=1000)) + "\n",
                encoding="utf-8",
            )
            result = validate_decisions(path)
            self.assertEqual(result["records"], 2)
            self.assertIn("non-decreasing", result["errors"][0]["error"])

    def test_error_limit_truncates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "decisions.jsonl"
            path.write_text("{}\n{}\n", encoding="utf-8")
            result = validate_decisions(path, error_limit=1)
            self.assertEqual(len(result["errors"]), 1)
            self.assertTrue(result["truncated"])


class TestValidateObservationsCgroupsGate(unittest.TestCase):
    def _write(self, data: list[dict]) -> Path:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "observations.jsonl"
        path.write_text("".join(json.dumps(item) + "\n" for item in data), encoding="utf-8")
        return path

    def test_default_accepts_empty_cgroups_and_reports_counts(self) -> None:
        path = self._write([observation(ts=1000, cgroups=[]), observation(ts=2000)])
        result = validate_observations(path)
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["cgroups_present"], 0)
        self.assertNotIn("cgroups_matched", result)

    def test_require_cgroups_rejects_empty_array_and_missing_field(self) -> None:
        cg = [{"name": "ace-workload.scope", "weight": 100, "usage_us": 5_000_000}]
        path = self._write(
            [
                observation(ts=1000, cgroups=cg),
                observation(ts=2000, cgroups=[]),
                observation(ts=3000),
            ]
        )
        result = validate_observations(path, require_cgroups=True)
        self.assertEqual(result["cgroups_present"], 1)
        self.assertEqual([error["line"] for error in result["errors"]], [2, 3])
        self.assertIn("at least one workload cgroup", result["errors"][0]["error"])

    def test_cgroup_name_requires_match(self) -> None:
        other = [{"name": "other.scope", "weight": 100, "usage_us": 5_000_000}]
        wanted = [{"name": "ace-workload.scope", "weight": 100, "usage_us": 5_000_000}]
        path = self._write(
            [observation(ts=1000, cgroups=other), observation(ts=2000, cgroups=wanted)]
        )
        result = validate_observations(path, cgroup_name="ace-workload.scope")
        self.assertEqual(result["cgroups_present"], 2)
        self.assertEqual(result["cgroups_matched"], 1)
        self.assertEqual([error["line"] for error in result["errors"]], [1])
        self.assertIn("ace-workload.scope", result["errors"][0]["error"])


class TestObservationV08Fields(unittest.TestCase):
    def test_psi_availability_flags_and_zero_placeholder(self) -> None:
        self.assertEqual(
            validate_observation_dict(
                observation(
                    psi_cpu_available=True,
                    psi_io_available=False,
                    psi_io_some=0.0,
                )
            ),
            [],
        )
        errors = validate_observation_dict(
            observation(psi_cpu_available=False, psi_cpu_some=0.34)
        )
        self.assertIn("psi_cpu_some must be 0 when psi_cpu_available is false", errors)
        errors = validate_observation_dict(
            observation(psi_cpu_available=1, psi_io_available="yes")
        )
        self.assertIn("psi_cpu_available must be a boolean", errors)
        self.assertIn("psi_io_available must be a boolean", errors)

    def test_local_cpu_group_valid(self) -> None:
        self.assertEqual(
            validate_observation_dict(
                observation(
                    cpuset_count=16,
                    cpu_util_max=0.845,
                    cpu_util_p95=0.845,
                    busy_cpu_count=0,
                )
            ),
            [],
        )
        self.assertEqual(
            validate_observation_dict(
                observation(
                    cpuset_count=8,
                    cpu_util_max=1.0,
                    cpu_util_p95=1.0,
                    busy_cpu_count=8,
                )
            ),
            [],
        )

    def test_local_cpu_group_must_be_complete(self) -> None:
        errors = validate_observation_dict(
            observation(cpuset_count=16, cpu_util_max=0.5)
        )
        self.assertTrue(
            any("local CPU fields must appear as a group" in error for error in errors)
        )
        self.assertTrue(
            any(
                "missing: cpu_util_p95, busy_cpu_count" in error
                for error in errors
            )
        )

    def test_local_cpu_field_ranges(self) -> None:
        errors = validate_observation_dict(
            observation(
                cpuset_count=0,
                cpu_util_max=1.2,
                cpu_util_p95=0.5,
                busy_cpu_count=1,
            )
        )
        self.assertIn("cpuset_count must be an integer >= 1", errors)
        self.assertIn("cpu_util_max must be within [0, 1]", errors)
        self.assertIn("busy_cpu_count must be <= cpuset_count", errors)

        errors = validate_observation_dict(
            observation(
                cpuset_count=4,
                cpu_util_max=0.5,
                cpu_util_p95=0.8,
                busy_cpu_count=5,
            )
        )
        self.assertIn("cpu_util_p95 must be <= cpu_util_max", errors)
        self.assertIn("busy_cpu_count must be <= cpuset_count", errors)

        errors = validate_observation_dict(
            observation(
                cpuset_count=True,
                cpu_util_max=float("nan"),
                cpu_util_p95=float("inf"),
                busy_cpu_count=-1,
            )
        )
        self.assertIn("cpuset_count must be an integer >= 1", errors)
        self.assertIn("cpu_util_max must be finite", errors)
        self.assertIn("cpu_util_p95 must be finite", errors)
        self.assertIn("busy_cpu_count must be an integer >= 0", errors)

    def test_old_records_without_new_fields_remain_valid(self) -> None:
        self.assertEqual(validate_observation_dict(observation()), [])


if __name__ == "__main__":
    unittest.main()
