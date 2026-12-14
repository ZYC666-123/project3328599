# SPDX-License-Identifier: Apache-2.0
"""The loop survives transient observer I/O errors and logs fallback accurately."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from agent.backend import MockBackend
from agent.decisions import DecisionLog, read_decisions
from agent.loop import AgentLoop
from agent.models import ApplyResult, Observation, Status
from agent.router import LoadClass, Router, RouterConfig
from agent.validation import validate_decision_dict


class ListObserver:
    def __init__(self, items: list[Observation]):
        self._items = list(items)

    def next_observation(self) -> Observation | None:
        return self._items.pop(0) if self._items else None


class FlakyObserver(ListObserver):
    def __init__(self, items: list[Observation]):
        super().__init__(items)
        self._fail_once = True

    def next_observation(self) -> Observation | None:
        if self._fail_once:
            self._fail_once = False
            raise OSError("transient read error")
        return super().next_observation()


class StopAfterOneObserver(ListObserver):
    def __init__(self, items: list[Observation]):
        super().__init__(items)
        self.loop: AgentLoop | None = None

    def next_observation(self) -> Observation | None:
        observation = super().next_observation()
        if self.loop is not None:
            self.loop.request_stop("test-stop")
        return observation


class FallbackBackend:
    def status(self) -> Status:
        return Status(state="disabled", fallback=True)

    def apply(self, policy: str, params: dict) -> ApplyResult:
        raise AssertionError("the loop must not apply while degraded")

    def unload(self) -> None:
        pass

    def list_policies(self):
        return []


class TestLoopResilience(unittest.TestCase):
    def test_request_stop_before_run_skips_all_windows(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            loop = AgentLoop(
                backend=MockBackend(switch_ms=0),
                observer=ListObserver([]),
                router=Router(),
                log=DecisionLog(Path(tmp) / "decisions.jsonl"),
                interval_ms=0,
                echo=False,
            )
            loop.request_stop("pre-run")

            stats = loop.run(steps=5, interval_s=0)

            self.assertTrue(loop.stop_requested)
            self.assertEqual(loop.stop_reason, "pre-run")
            self.assertEqual(stats.windows, 0)
            self.assertEqual(stats.requested_windows, 5)

    def test_request_stop_finishes_the_current_window_then_exits(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            observer = StopAfterOneObserver(
                [
                    Observation(ts=1_700_000_001_000, util=0.9, nr_running=6.0),
                    Observation(ts=1_700_000_002_000, util=0.9, nr_running=6.0),
                ]
            )
            loop = AgentLoop(
                backend=MockBackend(switch_ms=0),
                observer=observer,
                router=Router(RouterConfig(confirm_windows=1, min_dwell_ms=0)),
                log=DecisionLog(Path(tmp) / "decisions.jsonl"),
                interval_ms=0,
                echo=False,
            )
            observer.loop = loop

            stats = loop.run(steps=5, interval_s=0)

            self.assertTrue(loop.stop_requested)
            self.assertEqual(loop.stop_reason, "test-stop")
            self.assertEqual(stats.windows, 1)
            self.assertEqual(stats.observed_windows, 1)
            self.assertEqual(stats.decisions, 1)

    def test_observer_io_error_does_not_stop_the_loop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            observer = FlakyObserver(
                [
                    Observation(ts=1_700_000_001_000, util=0.9, nr_running=6.0),
                    Observation(ts=1_700_000_002_000, util=0.9, nr_running=6.0),
                ]
            )
            log = DecisionLog(Path(tmp) / "decisions.jsonl")
            loop = AgentLoop(
                backend=MockBackend(switch_ms=0),
                observer=observer,
                router=Router(),
                log=log,
                interval_ms=0,
                echo=False,
            )

            stats = loop.run(steps=3, interval_s=0)

            self.assertEqual(stats.windows, 3)
            self.assertEqual(stats.requested_windows, 3)
            self.assertEqual(stats.observed_windows, 2)
            self.assertEqual(stats.observation_errors, 1)
            self.assertEqual(stats.empty_windows, 0)
            self.assertEqual(stats.decisions, 1)
            self.assertEqual(stats.applied, 1)
            self.assertEqual(stats.failed, 0)

    def test_fallback_record_keeps_the_pre_degradation_class(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log = DecisionLog(Path(tmp) / "decisions.jsonl")
            loop = AgentLoop(
                backend=FallbackBackend(),
                observer=ListObserver(
                    [Observation(ts=1_700_000_001_000, util=0.9, nr_running=6.0)]
                ),
                router=Router(current=LoadClass.THROUGHPUT),
                log=log,
                interval_ms=0,
                echo=False,
            )

            stats = loop.run(steps=1, interval_s=0)

            self.assertTrue(stats.degraded)
            self.assertEqual(stats.observed_windows, 1)
            self.assertEqual(stats.degraded_windows, 1)
            self.assertEqual(stats.decisions, 0)
            records = list(read_decisions(log.path))
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0]["trigger"], "fallback")
            self.assertEqual(records[0]["load_class_from"], "throughput")
            self.assertTrue(records[0]["degraded"])
            self.assertEqual(validate_decision_dict(records[0]), [])


if __name__ == "__main__":
    unittest.main()
