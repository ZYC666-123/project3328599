# SPDX-License-Identifier: Apache-2.0
"""Router tests: classification, hysteresis, confirm windows, dwell, rollback."""

from __future__ import annotations

import unittest

from agent.models import Observation
from agent.router import LoadClass, Router, RouterConfig


def obs(ts: int, util: float = 0.5, nr: float = 4.0, p99: float = 1000.0) -> Observation:
    return Observation(ts=ts, util=util, nr_running=nr, runq_p99_us=p99)


class TestClassification(unittest.TestCase):
    def setUp(self) -> None:
        self.router = Router()

    def test_idle_hysteresis(self) -> None:
        low = obs(1000, util=0.05)
        mid = obs(2000, util=0.15)
        self.assertEqual(self.router.classify(low, LoadClass.MIXED), LoadClass.IDLE)
        self.assertEqual(self.router.classify(mid, LoadClass.MIXED), LoadClass.MIXED)
        self.assertEqual(self.router.classify(mid, LoadClass.IDLE), LoadClass.IDLE)

    def test_latency_hysteresis(self) -> None:
        above = obs(1000, util=0.4, nr=2, p99=3000)
        between = obs(2000, util=0.4, nr=2, p99=2000)
        self.assertEqual(self.router.classify(above, LoadClass.MIXED), LoadClass.LATENCY)
        self.assertEqual(self.router.classify(between, LoadClass.MIXED), LoadClass.MIXED)
        self.assertEqual(self.router.classify(between, LoadClass.LATENCY), LoadClass.LATENCY)

    def test_throughput_hysteresis(self) -> None:
        high = obs(1000, util=0.90, nr=6, p99=900)
        mid = obs(2000, util=0.80, nr=6, p99=900)
        self.assertEqual(self.router.classify(high, LoadClass.MIXED), LoadClass.THROUGHPUT)
        self.assertEqual(self.router.classify(mid, LoadClass.MIXED), LoadClass.MIXED)
        self.assertEqual(self.router.classify(mid, LoadClass.THROUGHPUT), LoadClass.THROUGHPUT)

    def test_idle_requires_low_runq(self) -> None:
        # util 低于 idle 阈值但 runq_p99 高于 latency_enter_us 时不应判 idle。
        busy_wait = obs(1000, util=0.05, nr=2, p99=9000)
        self.assertEqual(self.router.classify(busy_wait, LoadClass.MIXED), LoadClass.MIXED)

    def test_latency_requires_util_floor(self) -> None:
        # runq 高但 util 低于 idle_enter_util 时不应判 latency（整机不忙、局部等待）。
        low_util_wait = obs(1000, util=0.05, nr=2, p99=9000)
        self.assertEqual(self.router.classify(low_util_wait, LoadClass.MIXED), LoadClass.MIXED)


class TestDecisionRules(unittest.TestCase):
    def setUp(self) -> None:
        self.router = Router()

    def test_requires_confirm_windows(self) -> None:
        self.assertIsNone(self.router.decide(obs(1000, util=0.05, nr=1, p99=300)))
        decision = self.router.decide(obs(2000, util=0.05, nr=1, p99=300))
        self.assertIsNotNone(decision)
        assert decision is not None
        self.assertEqual(decision.from_class, LoadClass.MIXED)
        self.assertEqual(decision.load_class, LoadClass.IDLE)
        self.assertEqual(decision.policy, "scx_simple")
        self.assertEqual(decision.confirm_windows, 2)

    def test_single_spike_does_not_flap(self) -> None:
        self.router.decide(obs(1000, util=0.05, nr=1, p99=300))
        self.router.decide(obs(2000, util=0.05, nr=1, p99=300))
        self.assertIsNone(self.router.decide(obs(5000, util=0.95, nr=6, p99=900)))
        self.assertIsNone(self.router.decide(obs(6000, util=0.05, nr=1, p99=300)))
        self.assertIsNone(self.router.decide(obs(7000, util=0.05, nr=1, p99=300)))
        self.assertEqual(self.router.current, LoadClass.IDLE)

    def test_min_dwell_blocks_fast_switch(self) -> None:
        self.router.decide(obs(1000, util=0.05, nr=1, p99=300))
        first = self.router.decide(obs(2000, util=0.05, nr=1, p99=300))
        self.assertIsNotNone(first)
        assert first is not None
        latency = lambda ts: obs(ts, util=0.4, nr=2, p99=4000)  # noqa: E731
        self.assertIsNone(self.router.decide(latency(3000)))  # dwell 1 s
        self.assertIsNone(self.router.decide(latency(4000)))  # dwell 2 s < 2.5 s
        switched = self.router.decide(latency(5000))  # dwell 3 s
        self.assertIsNotNone(switched)
        assert switched is not None
        self.assertEqual(switched.policy, "scx_lavd")

    def test_rollback_requires_fresh_confirmation(self) -> None:
        self.router.decide(obs(1000, util=0.4, nr=2, p99=4000))
        decision = self.router.decide(obs(2000, util=0.4, nr=2, p99=4000))
        self.assertIsNotNone(decision)
        assert decision is not None
        self.router.rollback()
        self.assertEqual(self.router.current, LoadClass.MIXED)
        retry = obs(3000, util=0.4, nr=2, p99=4000)
        self.assertIsNone(self.router.decide(retry))
        self.assertIsNotNone(self.router.decide(obs(4000, util=0.4, nr=2, p99=4000)))

    def test_confidence_is_bounded(self) -> None:
        self.router.decide(obs(1000, util=0.95, nr=8, p99=900))
        decision = self.router.decide(obs(2000, util=0.95, nr=8, p99=900))
        self.assertIsNotNone(decision)
        assert decision is not None
        self.assertGreaterEqual(decision.confidence, 0.0)
        self.assertLessEqual(decision.confidence, 1.0)


    def test_allow_same_class_requires_confirmation(self) -> None:
        mixed = obs(1000, util=0.5, nr=2, p99=1000)
        self.assertIsNone(self.router.decide(mixed))
        self.assertIsNone(self.router.decide(mixed, allow_same_class=True))
        decision = self.router.decide(mixed, allow_same_class=True)
        self.assertIsNotNone(decision)
        assert decision is not None
        self.assertEqual(decision.from_class, LoadClass.MIXED)
        self.assertEqual(decision.load_class, LoadClass.MIXED)
        self.assertEqual(decision.policy, "scx_bpfland")

    def test_reload_discards_pending_confirmation(self) -> None:
        self.assertIsNone(self.router.decide(obs(1000, util=0.95, nr=8, p99=900)))
        config = RouterConfig.from_dict({"confirm_windows": 2})
        self.router.reload_config(config)
        self.assertIsNone(self.router.decide(obs(2000, util=0.95, nr=8, p99=900)))
        decision = self.router.decide(obs(3000, util=0.95, nr=8, p99=900))
        self.assertIsNotNone(decision)
        assert decision is not None


    def test_reload_keeps_current_class_and_new_mapping(self) -> None:
        self.router.decide(obs(1000, util=0.05, nr=1, p99=300))
        first = self.router.decide(obs(2000, util=0.05, nr=1, p99=300))
        assert first is not None
        self.assertEqual(first.load_class, LoadClass.IDLE)

        self.router.reload_config(
            RouterConfig.from_dict({"min_dwell_ms": 500, "policy_map": {"latency": "scx_ace"}})
        )
        self.assertIs(self.router.current, LoadClass.IDLE)
        latency = lambda ts: obs(ts, util=0.4, nr=2, p99=4000)  # noqa: E731
        self.assertIsNone(self.router.decide(latency(2500)))
        decision = self.router.decide(latency(3000))
        self.assertIsNotNone(decision)
        assert decision is not None
        self.assertEqual(decision.policy, "scx_ace")


class TestConfig(unittest.TestCase):
    def test_from_dict_merges_defaults(self) -> None:
        config = RouterConfig.from_dict(
            {
                "min_dwell_ms": 3000,
                "confirm_windows": 3,
                "hysteresis": {"idle_enter_util": 0.05},
                "policy_map": {"latency": "scx_ace"},
            }
        )
        self.assertEqual(config.min_dwell_ms, 3000)
        self.assertEqual(config.confirm_windows, 3)
        self.assertAlmostEqual(config.idle_enter_util, 0.05)
        self.assertEqual(config.policy_map["latency"], "scx_ace")
        self.assertEqual(config.policy_map["throughput"], "scx_rusty")

    def test_incomplete_policy_map_is_rejected_early(self) -> None:
        with self.assertRaises(ValueError):
            RouterConfig(policy_map={"latency": "scx_lavd"})


if __name__ == "__main__":
    unittest.main()
