# SPDX-License-Identifier: Apache-2.0
"""Learning policy selection: UCB exploration, persistence and loop rewards."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import Any

from agent.decisions import DecisionLog, read_decisions
from agent.learning import ContextualBandit, LearningConfig
from agent.loop import AgentLoop
from agent.models import ApplyResult, Observation, PolicyInfo, Status
from agent.router import LoadClass, Router, RouterConfig
from agent.verification import VerificationConfig


def obs(ts: int, *, util: float = 0.4, p99: float = 3000.0, nr: float = 2.0) -> Observation:
    return Observation(ts=ts, util=util, runq_p99_us=p99, nr_running=nr)


def learning_config(**overrides: Any) -> LearningConfig:
    values: dict[str, Any] = {
        "enabled": True,
        "exploration": 0.5,
        "candidates": {"latency": ("scx_lavd", "scx_rusty")},
    }
    values.update(overrides)
    return LearningConfig(**values)


class TestLearningConfig(unittest.TestCase):
    def test_reward_mode_defaults_to_binary(self) -> None:
        self.assertEqual(LearningConfig.from_dict(None).reward_mode, "binary")

    def test_reward_mode_accepts_graded(self) -> None:
        self.assertEqual(
            LearningConfig.from_dict({"reward_mode": "graded"}).reward_mode,
            "graded",
        )

    def test_reward_mode_rejects_unknown_value(self) -> None:
        with self.assertRaises(ValueError):
            LearningConfig.from_dict({"reward_mode": "soft"})


class TestContextualBandit(unittest.TestCase):
    def test_disabled_keeps_rule_policy(self) -> None:
        bandit = ContextualBandit(LearningConfig(candidates={"latency": ("scx_rusty",)}))
        context = bandit.context_key("latency", obs(1000))
        self.assertEqual(
            bandit.select(context, "latency", "scx_lavd", {"scx_lavd", "scx_rusty"}),
            "scx_lavd",
        )
        self.assertFalse(bandit.update(context, "scx_rusty", 1.0))
        self.assertEqual(bandit.stats(context), {})

    def test_ucb_explores_unvisited_arm_then_exploits_best_mean(self) -> None:
        bandit = ContextualBandit(learning_config())
        context = bandit.context_key("latency", obs(1000))
        available = {"scx_lavd", "scx_rusty"}

        self.assertEqual(bandit.select(context, "latency", "scx_lavd", available), "scx_lavd")
        bandit.update(context, "scx_lavd", 1.0)
        self.assertEqual(bandit.select(context, "latency", "scx_lavd", available), "scx_rusty")
        bandit.update(context, "scx_rusty", -1.0)
        self.assertEqual(bandit.select(context, "latency", "scx_lavd", available), "scx_lavd")

    def test_unavailable_candidates_are_filtered(self) -> None:
        bandit = ContextualBandit(learning_config())
        context = bandit.context_key("latency", obs(1000))
        self.assertEqual(
            bandit.select(context, "latency", "scx_lavd", {"scx_rusty"}),
            "scx_rusty",
        )

    def test_all_unavailable_candidates_do_not_fall_back(self) -> None:
        bandit = ContextualBandit(learning_config())
        self.assertEqual(
            bandit.candidates("latency", "scx_lavd", {"scx_simple"}), []
        )
        with self.assertRaises(ValueError):
            bandit.select("latency/u4/n2/p3", "latency", "scx_lavd", {"scx_simple"})

    def test_state_persists_across_instances(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "router-learning.json")
            config = learning_config(state_path=path)
            context = ContextualBandit(config).context_key("latency", obs(1000))

            first = ContextualBandit(config)
            first.update(context, "scx_lavd", 1.0)
            first.update(context, "scx_rusty", -1.0)

            second = ContextualBandit(config)
            stats = second.stats(context)
            self.assertEqual(stats["arms"]["scx_lavd"]["n"], 1)
            self.assertEqual(stats["arms"]["scx_lavd"]["total"], 1.0)
            self.assertEqual(stats["arms"]["scx_rusty"]["total"], -1.0)
            self.assertEqual(
                second.select(context, "latency", "scx_lavd", {"scx_lavd", "scx_rusty"}),
                "scx_lavd",
            )

    def test_non_object_state_root_is_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "router-learning.json"
            config = learning_config(state_path=str(path))
            for payload in ("[]", "null", '"x"', "123"):
                with self.subTest(payload=payload):
                    path.write_text(payload, encoding="utf-8")
                    bandit = ContextualBandit(config)
                    self.assertEqual(bandit._contexts, {})
                    self.assertIn("root must be a JSON object", bandit.last_error)

            path.write_bytes(b"\xff")
            bandit = ContextualBandit(config)
            self.assertEqual(bandit._contexts, {})
            self.assertIn("cannot load learning state", bandit.last_error)


class TestRouterLearningIntegration(unittest.TestCase):
    def test_validate_policies_rejects_missing_targets(self) -> None:
        router = Router()
        with self.assertRaises(ValueError):
            router.validate_policies({"scx_simple"})

    def test_decision_carries_learning_context(self) -> None:
        config = RouterConfig.from_dict(
            {
                "min_dwell_ms": 0,
                "confirm_windows": 1,
                "learning": {
                    "enabled": True,
                    "candidates": {"latency": ["scx_lavd", "scx_rusty"]},
                },
            }
        )
        router = Router(config)
        router.validate_policies(
            {"scx_simple", "scx_lavd", "scx_rusty", "scx_bpfland"}
        )
        decision = router.decide(obs(1000))
        self.assertIsNotNone(decision)
        assert decision is not None
        self.assertEqual(decision.policy, "scx_lavd")
        self.assertEqual(decision.policy_source, "learning")
        self.assertTrue(decision.learning_context.startswith("latency/"))
        self.assertTrue(router.record_reward(
            decision.load_class,
            decision.policy,
            1.0,
            context=decision.learning_context,
        ))


class SequenceObserver:
    def __init__(self, observations: list[Observation]):
        self._observations = list(observations)

    def next_observation(self) -> Observation | None:
        return self._observations.pop(0) if self._observations else None


class SamePolicyBackend:
    def __init__(self) -> None:
        self.applies: list[str] = []

    def status(self) -> Status:
        return Status(state="enabled", ops="scx_rusty")

    def apply(self, policy: str, params: dict) -> ApplyResult:
        self.applies.append(policy)
        return ApplyResult.success(policy, 0)

    def unload(self) -> None:
        pass

    def list_policies(self) -> list[PolicyInfo]:
        return []


class VerificationBackend:
    def __init__(self) -> None:
        self.ops: str | None = "scx_simple"
        self.applies: list[str] = []

    def status(self) -> Status:
        return Status(state="enabled", ops=self.ops)

    def apply(self, policy: str, params: dict) -> ApplyResult:
        self.applies.append(policy)
        self.ops = policy
        return ApplyResult.success(policy, 0)

    def unload(self) -> None:
        pass

    def list_policies(self) -> list[PolicyInfo]:
        return []


class TestLoopLearningIntegration(unittest.TestCase):
    def test_same_policy_apply_is_noop_not_a_switch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            backend = SamePolicyBackend()
            log = DecisionLog(Path(tmp) / "decisions.jsonl")
            loop = AgentLoop(
                backend=backend,
                observer=SequenceObserver(
                    [
                        obs(1000, util=0.95, p99=500, nr=6.0),
                        obs(2000, util=0.95, p99=500, nr=6.0),
                    ]
                ),
                router=Router(),
                log=log,
                interval_ms=0,
                echo=False,
            )

            stats = loop.run(steps=2, interval_s=0)

            self.assertEqual(stats.decisions, 1)
            self.assertEqual(stats.applied, 0)
            self.assertEqual(stats.noops, 1)
            record = next(iter(read_decisions(log.path)))
            self.assertTrue(record["apply"]["noop"])
            self.assertTrue(record["apply"]["ok"])

    def test_verification_result_rewards_the_bandit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = RouterConfig.from_dict(
                {
                    "min_dwell_ms": 0,
                    "confirm_windows": 1,
                    "learning": {
                        "enabled": True,
                        "candidates": {"latency": ["scx_lavd", "scx_rusty"]},
                    },
                }
            )
            router = Router(config)
            loop = AgentLoop(
                backend=VerificationBackend(),
                observer=SequenceObserver(
                    [
                        obs(1000),
                        obs(2000),
                        obs(3000, p99=1000),
                        obs(4000, p99=1000),
                        obs(5000, p99=1000),
                    ]
                ),
                router=router,
                log=DecisionLog(Path(tmp) / "decisions.jsonl"),
                interval_ms=0,
                echo=False,
                verification=VerificationConfig(
                    enabled=True,
                    warmup_windows=1,
                    sample_windows=3,
                ),
            )

            stats = loop.run(steps=5, interval_s=0)

            self.assertEqual(stats.applied, 1)
            self.assertEqual(stats.learning_updates, 1)
            context = next(iter(router.learning._contexts))
            self.assertEqual(router.learning.stats(context)["arms"]["scx_lavd"]["total"], 1.0)

    def test_graded_reward_uses_verification_score(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = RouterConfig.from_dict(
                {
                    "min_dwell_ms": 0,
                    "confirm_windows": 1,
                    "learning": {
                        "enabled": True,
                        "reward_mode": "graded",
                        "candidates": {"latency": ["scx_lavd", "scx_rusty"]},
                    },
                }
            )
            router = Router(config)
            loop = AgentLoop(
                backend=VerificationBackend(),
                observer=SequenceObserver(
                    [
                        obs(1000),
                        obs(2000),
                        obs(3000, p99=2775),
                        obs(4000, p99=2775),
                        obs(5000, p99=2775),
                    ]
                ),
                router=router,
                log=DecisionLog(Path(tmp) / "decisions.jsonl"),
                interval_ms=0,
                echo=False,
                verification=VerificationConfig(
                    enabled=True,
                    warmup_windows=1,
                    sample_windows=3,
                    max_regression_pct=15.0,
                ),
            )

            stats = loop.run(steps=5, interval_s=0)

            self.assertEqual(stats.applied, 1)
            self.assertEqual(stats.learning_updates, 1)
            context = next(iter(router.learning._contexts))
            self.assertEqual(router.learning.stats(context)["arms"]["scx_lavd"]["total"], 0.5)

    def test_graded_reward_clamps_near_zero_score(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = RouterConfig.from_dict(
                {
                    "min_dwell_ms": 0,
                    "confirm_windows": 1,
                    "learning": {
                        "enabled": True,
                        "reward_mode": "graded",
                        "candidates": {"latency": ["scx_lavd", "scx_rusty"]},
                    },
                }
            )
            router = Router(config)
            loop = AgentLoop(
                backend=VerificationBackend(),
                observer=SequenceObserver(
                    [
                        obs(1000),
                        obs(2000),
                        obs(3000),
                        obs(4000),
                        obs(5000),
                    ]
                ),
                router=router,
                log=DecisionLog(Path(tmp) / "decisions.jsonl"),
                interval_ms=0,
                echo=False,
                verification=VerificationConfig(
                    enabled=True,
                    warmup_windows=1,
                    sample_windows=3,
                    max_regression_pct=15.0,
                ),
            )

            stats = loop.run(steps=5, interval_s=0)

            self.assertEqual(stats.applied, 1)
            self.assertEqual(stats.learning_updates, 1)
            context = next(iter(router.learning._contexts))
            self.assertEqual(router.learning.stats(context)["arms"]["scx_lavd"]["total"], 0.05)


if __name__ == "__main__":
    unittest.main()
