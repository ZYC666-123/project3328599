# SPDX-License-Identifier: Apache-2.0
"""Samples observed while sched_ext is enabling/disabling must be discarded."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from agent.decisions import DecisionLog, read_decisions
from agent.loop import AgentLoop
from agent.models import ApplyResult, Observation, Status, PolicyInfo
from agent.router import Decision, LoadClass, Router


class SequenceObserver:
    def __init__(self, count: int, start_ts: int = 1_700_000_000_000):
        self._items = [
            Observation(ts=start_ts + index * 1000, util=0.9, nr_running=6.0)
            for index in range(count)
        ]

    def next_observation(self) -> Observation | None:
        return self._items.pop(0) if self._items else None


class SequenceBackend:
    def __init__(self, states: list[str]):
        self._states = list(states)
        self.applies: list[str] = []

    def status(self) -> Status:
        state = self._states.pop(0) if self._states else "enabled"
        return Status(state=state, ops="scx_lavd")

    def apply(self, policy: str, params: dict) -> ApplyResult:
        self.applies.append(policy)
        return ApplyResult.success(policy, 0)

    def unload(self) -> None:
        pass

    def list_policies(self) -> list[PolicyInfo]:
        return []


class RecordingRouter(Router):
    current = LoadClass.LATENCY

    def __init__(self) -> None:
        super().__init__(current=LoadClass.LATENCY)
        self.seen_ts: list[int] = []

    def decide(
        self, observation: Observation, allow_same_class: bool = False
    ) -> Decision:
        del allow_same_class
        self.seen_ts.append(observation.ts)
        return Decision(
            from_class=LoadClass.LATENCY,
            load_class=LoadClass.THROUGHPUT,
            policy="scx_rusty",
            reason="test",
            confidence=1.0,
            confirm_windows=1,
            dwell_ms=0,
        )

    def rollback(self, ts: int | None = None) -> None:
        pass

    def reset(self) -> None:
        pass


class TestSwitchWindowDiscard(unittest.TestCase):
    def test_switching_samples_do_not_reach_router_or_apply(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            observer = SequenceObserver(count=4)
            backend = SequenceBackend(["enabling", "enabled", "disabling", "enabled"])
            router = RecordingRouter()
            log = DecisionLog(Path(tmp) / "decisions.jsonl")
            loop = AgentLoop(
                backend=backend,
                observer=observer,
                router=router,
                log=log,
                interval_ms=0,
                echo=False,
            )

            stats = loop.run(steps=4, interval_s=0)

            self.assertEqual(stats.windows, 4)
            self.assertEqual(stats.observed_windows, 4)
            self.assertEqual(stats.switching_windows, 2)
            self.assertEqual(stats.degraded_windows, 0)
            self.assertEqual(router.seen_ts, [1_700_000_001_000, 1_700_000_003_000])
            self.assertEqual(backend.applies, ["scx_rusty", "scx_rusty"])
            self.assertEqual(stats.decisions, 2)
            self.assertEqual(stats.applied, 2)
            self.assertEqual(len(list(read_decisions(log.path))), 2)


if __name__ == "__main__":
    unittest.main()
