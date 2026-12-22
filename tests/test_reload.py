# SPDX-License-Identifier: Apache-2.0
"""Runtime profile reload: settings swap without restarting the loop."""

from __future__ import annotations

import os
import signal
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any, Callable, cast

from agent.cli import (
    _install_reload_handler,
    _load_reload_settings,
    _restore_reload_handler,
)
from agent.decisions import DecisionLog, read_decisions
from agent.learning import LearningConfig
from agent.loop import AgentLoop
from agent.models import ApplyResult, Observation, PolicyInfo, Status
from agent.router import LoadClass, Router, RouterConfig
from agent.verification import VerificationConfig

ROOT = Path(__file__).resolve().parents[1]
PROFILE = ROOT / "config" / "profiles" / "l1.yaml"


class HookObserver:
    """Calls a hook after returning the N-th observation, like a signal arriving."""

    def __init__(
        self,
        observations: list[Observation],
        hook: Callable[[], None],
        at: int,
    ) -> None:
        self._observations = list(observations)
        self._hook = hook
        self._at = at
        self.calls = 0

    def next_observation(self) -> Observation | None:
        self.calls += 1
        observation = self._observations.pop(0) if self._observations else None
        if self.calls == self._at:
            self._hook()
        return observation


class RecordingBackend:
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
        self.ops = None

    def list_policies(self) -> list[PolicyInfo]:
        return []


class RotatingBackend(RecordingBackend):
    """Backend whose advertised policy set can change between reloads."""

    def __init__(self, names: list[str]):
        super().__init__()
        self.names = list(names)

    def list_policies(self) -> list[PolicyInfo]:
        return [PolicyInfo(name) for name in self.names]


def idle(ts: int) -> Observation:
    return Observation(ts=ts, util=0.05, runq_p99_us=300)


def latency(ts: int) -> Observation:
    return Observation(ts=ts, util=0.4, runq_p99_us=4000)


def make_loop(
    tmp: str,
    observations: list[Observation],
    hook_at: int,
    loader: Callable[[], tuple[RouterConfig, VerificationConfig]],
) -> AgentLoop:
    holder: dict[str, AgentLoop] = {}
    loop = AgentLoop(
        backend=RecordingBackend(),
        observer=HookObserver(
            observations, lambda: holder["loop"].request_reload(), at=hook_at
        ),
        router=Router(),
        log=DecisionLog(Path(tmp) / "decisions.jsonl"),
        interval_ms=0,
        echo=False,
        verification=VerificationConfig(),
        reload_loader=loader,
    )
    holder["loop"] = loop
    return loop


class TestRuntimeReload(unittest.TestCase):
    def test_reload_applies_new_policy_map_and_dwell(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            loads = {"count": 0}

            def loader():
                loads["count"] += 1
                return (
                    RouterConfig.from_dict(
                        {"min_dwell_ms": 0, "policy_map": {"latency": "scx_ace"}}
                    ),
                    VerificationConfig(max_regression_pct=25.0),
                )

            loop = make_loop(
                tmp,
                [idle(1000), idle(2000), latency(3000), latency(4000)],
                hook_at=2,
                loader=loader,
            )
            stats = loop.run(steps=4, interval_s=0)

            self.assertEqual(loads["count"], 1)
            self.assertEqual(stats.failed, 0)
            backend = loop.backend
            assert isinstance(backend, RecordingBackend)
            self.assertEqual(backend.applies, ["scx_simple", "scx_ace"])
            self.assertIs(loop.router.current, LoadClass.LATENCY)
            self.assertEqual(loop.verifier.config.max_regression_pct, 25.0)
            decisions = list(read_decisions(loop.log.path))
            self.assertEqual([record["policy_to"] for record in decisions], ["scx_simple", "scx_ace"])

    def test_reload_refreshes_learning_candidate_whitelist(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            policy_map = {
                name: "scx_simple"
                for name in ("idle", "latency", "throughput", "mixed")
            }
            learning = LearningConfig(
                enabled=True,
                candidates={"latency": ("scx_simple", "scx_ace")},
            )
            router = Router(
                RouterConfig(
                    min_dwell_ms=0,
                    confirm_windows=1,
                    policy_map=policy_map,
                    learning=learning,
                )
            )
            router.validate_policies({"scx_simple"})
            probe = latency(3000)
            context = router.learning.context_key("latency", probe)
            router.record_reward(LoadClass.LATENCY, "scx_simple", -1.0, context=context)
            router.record_reward(LoadClass.LATENCY, "scx_ace", 1.0, context=context)

            backend = RotatingBackend(["scx_simple"])
            fresh_learning = LearningConfig(
                enabled=True,
                candidates={"latency": ("scx_simple", "scx_ace")},
            )
            loop = AgentLoop(
                backend=backend,
                observer=HookObserver([], lambda: None, at=0),
                router=router,
                log=DecisionLog(Path(tmp) / "decisions.jsonl"),
                interval_ms=0,
                echo=False,
                verification=VerificationConfig(),
                reload_loader=lambda: (
                    RouterConfig(
                        min_dwell_ms=0,
                        confirm_windows=1,
                        policy_map=policy_map,
                        learning=fresh_learning,
                    ),
                    VerificationConfig(),
                ),
            )

            backend.names.append("scx_ace")
            loop._reload_requested = True
            loop._maybe_reload()

            decision = router.decide(probe)
            self.assertIsNotNone(decision)
            assert decision is not None
            self.assertEqual(decision.policy, "scx_ace")
            self.assertEqual(decision.policy_source, "learning")

    def test_reload_accepts_default_policy_map_sentinel(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            policy_map = {
                name: "default"
                for name in ("idle", "latency", "throughput", "mixed")
            }
            backend = RotatingBackend(["scx_simple"])
            loop = AgentLoop(
                backend=backend,
                observer=HookObserver([], lambda: None, at=0),
                router=Router(),
                log=DecisionLog(Path(tmp) / "decisions.jsonl"),
                interval_ms=0,
                echo=False,
                verification=VerificationConfig(),
                reload_loader=lambda: (
                    RouterConfig(
                        min_dwell_ms=0,
                        confirm_windows=1,
                        policy_map=policy_map,
                    ),
                    VerificationConfig(),
                ),
            )

            loop._reload_requested = True
            loop._maybe_reload()

            self.assertEqual(loop.router.config.policy_map["latency"], "default")
            decision = loop.router.decide(latency(3000))
            self.assertIsNotNone(decision)
            assert decision is not None
            self.assertEqual(decision.policy, "default")

    def test_bad_reload_keeps_running_with_old_settings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            def loader():
                raise ValueError("bad yaml")

            loop = make_loop(
                tmp,
                [idle(1000), idle(2000), idle(3000)],
                hook_at=1,
                loader=loader,
            )
            original = loop.router.config
            stats = loop.run(steps=3, interval_s=0)

            self.assertEqual(stats.windows, 3)
            self.assertEqual(stats.failed, 0)
            self.assertIs(loop.router.config, original)
            self.assertFalse(loop._reload_requested)

    def test_profile_loader_returns_swappable_configs(self) -> None:
        router_config, verification = _load_reload_settings(str(PROFILE))
        self.assertIsInstance(router_config, RouterConfig)
        self.assertIsInstance(verification, VerificationConfig)

    def test_sighup_requests_reload_and_restores_handler(self) -> None:
        class StubLoop:
            requested = 0

            def request_reload(self) -> None:
                self.requested += 1

        loop = StubLoop()
        previous = _install_reload_handler(cast(Any, loop))
        try:
            os.kill(os.getpid(), signal.SIGHUP)
            time.sleep(0.02)
            self.assertEqual(loop.requested, 1)
        finally:
            _restore_reload_handler(previous)
        self.assertIs(signal.getsignal(signal.SIGHUP), previous)


if __name__ == "__main__":
    unittest.main()
