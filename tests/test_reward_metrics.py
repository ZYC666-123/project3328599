# SPDX-License-Identifier: Apache-2.0
"""Business-metric reward (ace.workload.v1) parsing and gain semantics."""

from __future__ import annotations

import unittest

from agent.reward_metrics import (
    eligible,
    fields_for_class,
    gain,
    index,
    parse_metrics,
    reward,
)


def window(**overrides):
    record = {
        "schema": "ace.workload.v1",
        "operation": "GET",
        "ts": 2000,
        "window_ms": 1000,
        "source": "verified_completions",
        "scope": "window",
        "run_id": "r1",
        "series_id": "s1",
        "estimated": False,
        "requests": 120,
        "errors": 0,
        "throughput_req_s": 120.0,
        "latency_p50_us": 80.0,
        "latency_p99_us": 150.0,
        "decision_eligible": True,
    }
    record.update(overrides)
    return record


def build(**overrides):
    record = {
        "schema": "ace.workload.v1",
        "operation": "BUILD",
        "ts": 3000,
        "window_ms": None,
        "source": "make",
        "scope": "run",
        "estimated": False,
        "decision_eligible": True,
        "build_id": "b1",
        "jobs": 16,
        "cpuset": "0-15",
        "cpuset_cores": 16,
        "profile": "throughput",
        "build_duration_s": 9.0,
        "builds_per_s": 1 / 9.0,
    }
    record.update(overrides)
    return record


class TestParse(unittest.TestCase):
    def test_parses_schema_records(self) -> None:
        records = parse_metrics(
            ['{"schema": "ace.workload.v1", "operation": "GET", "ts": 1}\n', "\n"]
        )
        self.assertEqual(len(records), 1)

    def test_rejects_non_schema_line(self) -> None:
        with self.assertRaises(ValueError):
            parse_metrics(['{"operation": "GET"}'])

    def test_eligible_requires_decision_flag_and_not_estimated(self) -> None:
        self.assertTrue(eligible(window()))
        self.assertFalse(eligible(window(decision_eligible=False)))
        self.assertFalse(eligible(window(estimated=True)))
        self.assertFalse(eligible(window(schema="other")))

    def test_index_keys_by_operation_and_ts(self) -> None:
        records = [
            window(operation="GET", ts=2000),
            window(operation="SET", ts=2000),
            window(operation="GET", ts=3000),
        ]
        aligned = index(records)
        self.assertEqual(aligned[("GET", 2000)]["operation"], "GET")
        self.assertEqual(aligned[("SET", 2000)]["operation"], "SET")
        self.assertNotIn(("GET", 3001), aligned)


class TestGain(unittest.TestCase):
    def test_throughput_gain_positive_better(self) -> None:
        self.assertAlmostEqual(gain(window(), window(throughput_req_s=126.0), "throughput_req_s"), 0.05)
        self.assertAlmostEqual(gain(window(), window(throughput_req_s=114.0), "throughput_req_s"), -0.05)

    def test_latency_lower_is_positive(self) -> None:
        self.assertAlmostEqual(gain(window(), window(latency_p99_us=135.0), "latency_p99_us"), 0.10)
        self.assertAlmostEqual(gain(window(), window(latency_p99_us=165.0), "latency_p99_us"), -0.10)

    def test_builds_per_s_gain(self) -> None:
        reference = build(build_duration_s=9.0, builds_per_s=1 / 9.0)
        candidate = build(build_duration_s=8.0, builds_per_s=1 / 8.0)
        self.assertAlmostEqual(gain(reference, candidate, "builds_per_s"), 0.125)

    def test_rejects_ineligible(self) -> None:
        with self.assertRaises(ValueError):
            gain(window(), window(decision_eligible=False), "throughput_req_s")
        with self.assertRaises(ValueError):
            gain(window(), window(estimated=True), "throughput_req_s")

    def test_rejects_incomparable_series(self) -> None:
        with self.assertRaises(ValueError):
            gain(window(), window(series_id="s2"), "throughput_req_s")

    def test_rejects_incomparable_build(self) -> None:
        with self.assertRaises(ValueError):
            gain(build(), build(build_id="b2"), "builds_per_s")

    def test_rejects_wrong_source_scope(self) -> None:
        with self.assertRaises(ValueError):
            gain(window(source="redis_progress"), window(), "throughput_req_s")
        with self.assertRaises(ValueError):
            gain(build(), window(), "builds_per_s")

    def test_rejects_zero_denominator(self) -> None:
        with self.assertRaises(ValueError):
            gain(window(throughput_req_s=0.0), window(), "throughput_req_s")

    def test_rejects_unknown_field(self) -> None:
        with self.assertRaises(ValueError):
            gain(window(), window(), "util")


class TestReward(unittest.TestCase):
    def test_ok_and_score_scale_by_threshold(self) -> None:
        result = reward(window(), window(throughput_req_s=126.0), ("throughput_req_s",), 15.0)
        self.assertTrue(result.ok)
        self.assertAlmostEqual(result.score, 0.05 / 0.15, places=3)

    def test_regression_beyond_threshold_fails(self) -> None:
        result = reward(window(), window(throughput_req_s=96.0), ("throughput_req_s",), 15.0)
        self.assertFalse(result.ok)
        self.assertAlmostEqual(result.score, -1.0, places=3)

    def test_worst_field_drives_score(self) -> None:
        # throughput better (+5%), latency worse (-10%) -> min gain = latency.
        candidate = window(throughput_req_s=126.0, latency_p99_us=165.0)
        result = reward(window(), candidate, ("throughput_req_s", "latency_p99_us"), 15.0)
        self.assertTrue(result.ok)  # -10% is within the 15% threshold
        self.assertAlmostEqual(result.score, -0.10 / 0.15, places=3)

    def test_empty_fields_is_neutral(self) -> None:
        result = reward(window(), window(), (), 15.0)
        self.assertTrue(result.ok)
        self.assertEqual(result.score, 0.0)


class TestFieldsForClass(unittest.TestCase):
    def test_mapping(self) -> None:
        self.assertEqual(fields_for_class("latency"), ("latency_p99_us", "latency_p50_us"))
        self.assertEqual(fields_for_class("throughput"), ("builds_per_s",))
        self.assertEqual(fields_for_class("mixed"), ("throughput_req_s", "latency_p99_us"))
        self.assertEqual(fields_for_class("idle"), ())


if __name__ == "__main__":
    unittest.main()
