# SPDX-License-Identifier: Apache-2.0
"""Agent loop integration for post-switch verification rollback."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from agent.backend import MockBackend
from agent.decisions import DecisionLog, read_decisions
from agent.loop import AgentLoop
from agent.models import ApplyResult, Observation, PolicyInfo, Status
from agent.router import LoadClass, Router, RouterConfig
from agent.validation import validate_decisions
from agent.verification import VerificationConfig


class SequenceObserver:
    def __init__(self, observations: list[Observation]):
        self._observations = list(observations)

    def next_observation(self) -> Observation | None:
        return self._observations.pop(0) if self._observations else None


class RecordingBackend:
    def __init__(self, fail_restore: bool = False):
        self.ops: str | None = "scx_simple"
        self.fail_restore = fail_restore
        self.applies: list[str] = []
        self.unloads = 0

    def status(self) -> Status:
        return Status(state="enabled", ops=self.ops)

    def apply(self, policy: str, params: dict) -> ApplyResult:
        if self.fail_restore and policy == "scx_simple":
            return ApplyResult.failure("E_LOAD_FAIL", "restore failed")
        self.applies.append(policy)
        self.ops = policy
        return ApplyResult.success(policy, 0)

    def unload(self) -> None:
        self.unloads += 1
        self.ops = None

    def list_policies(self) -> list[PolicyInfo]:
        return []


def obs(ts: int, *, util: float = 0.5, p99: float = 3000.0) -> Observation:
    return Observation(ts=ts, util=util, runq_p99_us=p99)


def verify_config() -> VerificationConfig:
    return VerificationConfig(
        enabled=True,
        warmup_windows=1,
        sample_windows=3,
        max_regression_pct=15.0,
    )


def run_loop(tmp: str, backend: RecordingBackend, observations: list[Observation]):
    log = DecisionLog(Path(tmp) / "decisions.jsonl")
    loop = AgentLoop(
        backend=backend,
        observer=SequenceObserver(observations),
        router=Router(),
        log=log,
        interval_ms=0,
        echo=False,
        verification=verify_config(),
    )
    return loop, loop.run(steps=len(observations), interval_s=0), log


class TestLoopVerification(unittest.TestCase):
    def test_regression_rolls_back_to_previous_policy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            observations = [
                obs(1000),
                obs(2000),
                obs(3000),
                obs(4000, p99=9000),
                obs(5000, p99=9000),
                obs(6000, p99=9000),
            ]
            backend = RecordingBackend()
            loop, stats, log = run_loop(tmp, backend, observations)

            self.assertEqual(stats.decisions, 1)
            self.assertEqual(stats.applied, 1)
            self.assertEqual(stats.rollbacks, 1)
            self.assertEqual(stats.failed, 0)
            self.assertFalse(stats.degraded)
            self.assertEqual(backend.applies, ["scx_lavd", "scx_simple"])
            self.assertIs(loop.router.current, LoadClass.MIXED)

            records = list(read_decisions(log.path))
            self.assertEqual([record["trigger"] for record in records], ["router", "rollback"])
            rollback = records[1]
            self.assertEqual(rollback["policy_from"], "scx_lavd")
            self.assertEqual(rollback["policy_to"], "scx_simple")
            self.assertFalse(rollback["verification"]["ok"])
            self.assertTrue(rollback["apply"]["ok"])

    def test_passing_verification_keeps_the_switch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            observations = [
                obs(1000),
                obs(2000),
                obs(3000),
                obs(4000, p99=1000),
                obs(5000, p99=1000),
                obs(6000, p99=1000),
            ]
            backend = RecordingBackend()
            loop, stats, log = run_loop(tmp, backend, observations)

            self.assertEqual(stats.decisions, 1)
            self.assertEqual(stats.rollbacks, 0)
            self.assertEqual(backend.applies, ["scx_lavd"])
            self.assertIs(loop.router.current, LoadClass.LATENCY)
            self.assertEqual(len(list(read_decisions(log.path))), 1)

    def test_failed_restore_enters_degraded_mode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            observations = [
                obs(1000),
                obs(2000),
                obs(3000),
                obs(4000, p99=9000),
                obs(5000, p99=9000),
                obs(6000, p99=9000),
            ]
            backend = RecordingBackend(fail_restore=True)
            _, stats, log = run_loop(tmp, backend, observations)

            self.assertEqual(stats.rollbacks, 1)
            self.assertEqual(stats.failed, 1)
            self.assertTrue(stats.degraded)
            triggers = [record["trigger"] for record in read_decisions(log.path)]
            self.assertEqual(triggers, ["router", "rollback", "degraded"])

    def test_rollback_without_initial_policy_unloads(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            observations = [
                obs(1000),
                obs(2000),
                obs(3000),
                obs(4000, p99=9000),
                obs(5000, p99=9000),
                obs(6000, p99=9000),
            ]
            backend = RecordingBackend()
            backend.ops = None
            _, stats, log = run_loop(tmp, backend, observations)

            self.assertEqual(stats.rollbacks, 1)
            self.assertEqual(stats.failed, 0)
            self.assertEqual(backend.applies, ["scx_lavd"])
            self.assertEqual(backend.unloads, 1)
            rollback = list(read_decisions(log.path))[1]
            self.assertEqual(rollback["trigger"], "rollback")
            self.assertEqual(rollback["policy_to"], "default")
            self.assertTrue(rollback["apply"]["ok"])

    def test_rollback_cooldown_prevents_repeated_switching(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            observations = [
                obs(1000),
                obs(2000),
                obs(3000),
                obs(4000, p99=9000),
                obs(5000, p99=9000),
                obs(6000, p99=9000),
            ] + [obs(ts, p99=9000) for ts in range(7000, 17000, 1000)]
            backend = RecordingBackend()
            _, stats, log = run_loop(tmp, backend, observations)

            self.assertEqual(stats.decisions, 1)
            self.assertEqual(stats.applied, 1)
            self.assertEqual(stats.rollbacks, 1)
            self.assertEqual(backend.applies, ["scx_lavd", "scx_simple"])
            self.assertEqual(
                [record["trigger"] for record in read_decisions(log.path)],
                ["router", "rollback"],
            )

    def test_verification_failure_restores_policy_after_switch_to_default(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            observations = [
                obs(1000),
                obs(2000),
                obs(3000),
                obs(4000, p99=9000),
                obs(5000, p99=9000),
                obs(6000, p99=9000),
            ]
            backend = MockBackend(switch_ms=0)
            self.assertTrue(backend.apply("scx_simple", {}).ok)
            log = DecisionLog(Path(tmp) / "decisions.jsonl")
            router = Router(
                RouterConfig(
                    confirm_windows=1,
                    policy_map={
                        "idle": "scx_simple",
                        "latency": "default",
                        "throughput": "scx_simple",
                        "mixed": "scx_simple",
                    },
                )
            )
            loop = AgentLoop(
                backend=backend,
                observer=SequenceObserver(observations),
                router=router,
                log=log,
                interval_ms=0,
                echo=False,
                verification=verify_config(),
            )

            stats = loop.run(steps=len(observations), interval_s=0)

            self.assertEqual(stats.applied, 1)
            self.assertEqual(stats.rollbacks, 1)
            self.assertEqual(stats.failed, 0)
            self.assertEqual(backend.status().state, "enabled")
            self.assertEqual(backend.status().ops, "scx_simple")
            records = list(read_decisions(log.path))
            self.assertEqual([record["trigger"] for record in records], ["router", "rollback"])
            self.assertEqual(records[0]["policy_from"], "scx_simple")
            self.assertEqual(records[0]["policy_to"], "default")
            self.assertEqual(records[1]["policy_to"], "scx_simple")
            self.assertEqual(validate_decisions(log.path)["errors"], [])


if __name__ == "__main__":
    unittest.main()
