# SPDX-License-Identifier: Apache-2.0
"""Post-switch performance verification."""

from __future__ import annotations

import unittest
from typing import Any

from agent.models import Observation
from agent.router import LoadClass
from agent.verification import VerificationConfig, VerificationResult, Verifier


def obs(ts: int, *, util: float = 0.5, p99: float = 1000.0) -> Observation:
    return Observation(ts=ts, util=util, runq_p99_us=p99)


def verifier(**overrides: Any) -> Verifier:
    config: dict[str, Any] = {
        "enabled": True,
        "warmup_windows": 1,
        "sample_windows": 3,
        "max_regression_pct": 15.0,
    }
    config.update(overrides)
    return Verifier(VerificationConfig(**config))


class TestVerification(unittest.TestCase):
    def test_disabled_does_not_start(self) -> None:
        pending = Verifier(VerificationConfig(enabled=False)).start(
            LoadClass.MIXED,
            LoadClass.LATENCY,
            "scx_simple",
            "scx_lavd",
            obs(0, p99=3000),
        )
        self.assertIsNone(pending)

    def test_idle_target_does_not_start(self) -> None:
        pending = verifier().start(
            LoadClass.LATENCY,
            LoadClass.IDLE,
            "scx_lavd",
            "scx_simple",
            obs(0, p99=1000),
        )
        self.assertIsNone(pending)

    def test_latency_passes_after_warmup_and_samples(self) -> None:
        v = verifier()
        pending = v.start(
            LoadClass.MIXED,
            LoadClass.LATENCY,
            "scx_simple",
            "scx_lavd",
            obs(0, p99=3000),
        )
        assert pending is not None
        self.assertIsNone(v.observe(pending, obs(1000, p99=4000)))  # warmup
        self.assertIsNone(v.observe(pending, obs(2000, p99=2000)))
        self.assertIsNone(v.observe(pending, obs(3000, p99=2100)))
        result = v.observe(pending, obs(4000, p99=2200))
        self.assertIsNotNone(result)
        assert result is not None
        self.assertTrue(result.ok)
        self.assertEqual(result.checks[0]["metric"], "runq_p99_us")
        self.assertGreater(result.score, 0.0)
        self.assertIn("score", result.to_dict())

    def test_score_is_normalized_by_regression_threshold(self) -> None:
        v = verifier(max_regression_pct=10.0)
        pending = v.start(
            LoadClass.MIXED,
            LoadClass.LATENCY,
            "scx_simple",
            "scx_lavd",
            obs(0, p99=3000),
        )
        assert pending is not None
        v.observe(pending, obs(1000, p99=3000))
        result: VerificationResult | None = None
        for index in range(3):
            result = v.observe(pending, obs(2000 + index, p99=2850))
        self.assertIsNotNone(result)
        assert result is not None
        self.assertTrue(result.ok)
        self.assertEqual(result.score, 0.5)
        self.assertEqual(result.checks[0]["improvement_pct"], 5.0)

    def test_zero_baseline_improvement_branches(self) -> None:
        self.assertEqual(Verifier._improvement("runq_p99_us", 0.0, 0.0), 0.0)
        self.assertEqual(Verifier._improvement("runq_p99_us", 0.0, 10.0), -1.0)
        self.assertEqual(Verifier._improvement("util", 0.0, 0.0), 0.0)
        self.assertEqual(Verifier._improvement("util", 0.0, 0.1), 1.0)

    def test_latency_regression_fails(self) -> None:
        v = verifier()
        pending = v.start(
            LoadClass.MIXED,
            LoadClass.LATENCY,
            "scx_simple",
            "scx_lavd",
            obs(0, p99=3000),
        )
        assert pending is not None
        v.observe(pending, obs(1000, p99=4000))
        result: VerificationResult | None = None
        for index in range(3):
            result = v.observe(pending, obs(2000 + index, p99=5000))
        self.assertIsNotNone(result)
        assert result is not None
        self.assertFalse(result.ok)
        self.assertIn("runq_p99_us", result.reason)
        self.assertEqual(result.score, -1.0)

    def test_throughput_uses_util(self) -> None:
        v = verifier()
        pending = v.start(
            LoadClass.MIXED,
            LoadClass.THROUGHPUT,
            "scx_simple",
            "scx_rusty",
            obs(0, util=0.9),
        )
        assert pending is not None
        v.observe(pending, obs(1000, util=0.9))
        v.observe(pending, obs(2000, util=0.8))
        v.observe(pending, obs(3000, util=0.82))
        result = v.observe(pending, obs(4000, util=0.81))
        self.assertIsNotNone(result)
        assert result is not None
        self.assertTrue(result.ok)
        self.assertEqual(result.checks[0]["metric"], "util")

    def test_mixed_fails_if_either_metric_regresses(self) -> None:
        v = verifier()
        pending = v.start(
            LoadClass.LATENCY,
            LoadClass.MIXED,
            "scx_lavd",
            "scx_bpfland",
            obs(0, util=0.5, p99=3000),
        )
        assert pending is not None
        v.observe(pending, obs(1000, util=0.5, p99=3000))
        v.observe(pending, obs(2000, util=0.1, p99=3000))
        v.observe(pending, obs(3000, util=0.1, p99=3000))
        result = v.observe(pending, obs(4000, util=0.1, p99=3000))
        self.assertIsNotNone(result)
        assert result is not None
        self.assertFalse(result.ok)
        self.assertIn("util", result.reason)


if __name__ == "__main__":
    unittest.main()
