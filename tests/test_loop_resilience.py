# SPDX-License-Identifier: Apache-2.0
"""The loop survives transient observer I/O errors and logs fallback accurately."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from typing import cast

from agent.backend import BackendError, MockBackend
from agent.decisions import DecisionLog, read_decisions, replay
from agent.loop import AgentLoop
from agent.models import ApplyResult, ErrorCode, Observation, PolicyInfo, Status
from agent.observer import JsonlObserver
from agent.router import LoadClass, Router, RouterConfig
from agent.validation import validate_decision_dict, validate_decisions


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

    def list_policies(self) -> list[PolicyInfo]:
        return []


class FaultyBackend(MockBackend):
    def __init__(self, *, fail_status: int = 0, fail_apply: int = 0):
        super().__init__(switch_ms=0)
        self.fail_status = fail_status
        self.fail_apply = fail_apply

    def status(self) -> Status:
        if self.fail_status > 0:
            self.fail_status -= 1
            raise BackendError(ErrorCode.UNKNOWN, "status failed")
        return super().status()

    def apply(self, policy: str, params: dict) -> ApplyResult:
        if self.fail_apply > 0:
            self.fail_apply -= 1
            raise BackendError(ErrorCode.UNKNOWN, "apply failed")
        return super().apply(policy, params)


class FailingLog:
    def __init__(self) -> None:
        self.records: list[dict] = []

    def append(self, record: dict) -> None:
        self.records.append(record)
        raise OSError("disk full")


def nonfinite_line(ts: int, util: float) -> bytes:
    return (
        json.dumps(
            {
                "ts": ts,
                "window_ms": 1000,
                "util": util,
                "nr_running": 3.1,
                "runq_p99_us": 820,
                "wakeup_rate": 1200,
                "ctx_switch_rate": 9800,
                "psi_cpu_some": 0.34,
                "psi_io_some": 0.05,
            }
        )
        + "\n"
    ).encode()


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

    def test_status_backend_error_does_not_stop_the_loop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            backend = FaultyBackend(fail_status=1)
            loop = AgentLoop(
                backend=backend,
                observer=ListObserver(
                    [
                        Observation(ts=1_700_000_001_000, util=0.9, nr_running=6.0),
                        Observation(ts=1_700_000_002_000, util=0.9, nr_running=6.0),
                    ]
                ),
                router=Router(RouterConfig(confirm_windows=1, min_dwell_ms=0)),
                log=DecisionLog(Path(tmp) / "decisions.jsonl"),
                interval_ms=0,
                echo=False,
            )

            stats = loop.run(steps=2, interval_s=0)

            self.assertEqual(stats.windows, 2)
            self.assertEqual(stats.observed_windows, 2)
            self.assertEqual(stats.status_errors, 1)
            self.assertEqual(stats.decisions, 1)
            self.assertEqual(stats.applied, 1)
            self.assertEqual(stats.failed, 0)

    def test_apply_backend_error_is_logged_as_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log = DecisionLog(Path(tmp) / "decisions.jsonl")
            loop = AgentLoop(
                backend=FaultyBackend(fail_apply=1),
                observer=ListObserver(
                    [Observation(ts=1_700_000_001_000, util=0.9, nr_running=6.0)]
                ),
                router=Router(RouterConfig(confirm_windows=1, min_dwell_ms=0)),
                log=log,
                interval_ms=0,
                echo=False,
            )

            stats = loop.run(steps=1, interval_s=0)

            self.assertEqual(stats.decisions, 1)
            self.assertEqual(stats.applied, 0)
            self.assertEqual(stats.failed, 1)
            record = next(iter(read_decisions(log.path)))
            self.assertFalse(record["apply"]["ok"])
            self.assertEqual(record["apply"]["error"]["code"], ErrorCode.UNKNOWN.value)

    def test_non_finite_jsonl_windows_do_not_crash_the_loop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "observations.jsonl"
            path.write_bytes(
                nonfinite_line(1_700_000_001_000, float("nan"))
                + nonfinite_line(1_700_000_002_000, float("inf"))
            )
            loop = AgentLoop(
                backend=MockBackend(switch_ms=0),
                observer=JsonlObserver(path),
                router=Router(),
                log=DecisionLog(Path(tmp) / "decisions.jsonl"),
                interval_ms=0,
                echo=False,
            )

            stats = loop.run(steps=2, interval_s=0)

            self.assertEqual(stats.windows, 2)
            self.assertEqual(stats.observed_windows, 0)
            self.assertEqual(stats.empty_windows, 2)
            self.assertFalse(stats.degraded)

    def test_mixed_start_applies_policy_on_disabled_backend(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "decisions.jsonl"
            config = RouterConfig.from_dict({"policy_map": {"mixed": "scx_rusty"}})
            mixed = [
                Observation(ts=1_700_000_000_000 + i * 1000, util=0.55,
                            nr_running=3.5, runq_p99_us=1200)
                for i in range(4)
            ]
            loop = AgentLoop(
                backend=MockBackend(switch_ms=0),
                observer=ListObserver(mixed),
                router=Router(config),
                log=DecisionLog(path),
                interval_ms=0,
                echo=False,
            )

            stats = loop.run(steps=4, interval_s=0)

            self.assertEqual(stats.decisions, 1)
            self.assertEqual(stats.applied, 1)
            self.assertEqual(stats.failed, 0)
            self.assertEqual(validate_decisions(path)["errors"], [])
            records = list(read_decisions(path))
            self.assertEqual(len(records), 1)
            record = records[0]
            self.assertEqual(record["load_class_from"], "mixed")
            self.assertEqual(record["load_class_to"], "mixed")
            self.assertEqual(record["policy_from"], "default")
            self.assertEqual(record["policy_to"], "scx_rusty")
            result = replay(path, Router(RouterConfig.from_dict(
                {"policy_map": {"mixed": "scx_rusty"}}
            )))
            self.assertEqual(result.total, 1)
            self.assertEqual(result.matched, 1)

    def test_mixed_start_logs_noop_when_policy_already_active(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "decisions.jsonl"
            config = RouterConfig.from_dict({"policy_map": {"mixed": "scx_rusty"}})
            backend = MockBackend(switch_ms=0)
            self.assertTrue(backend.apply("scx_rusty", {}).ok)
            mixed = [
                Observation(ts=1_700_000_000_000 + i * 1000, util=0.55,
                            nr_running=3.5, runq_p99_us=1200)
                for i in range(4)
            ]
            loop = AgentLoop(
                backend=backend,
                observer=ListObserver(mixed),
                router=Router(config),
                log=DecisionLog(path),
                interval_ms=0,
                echo=False,
            )

            stats = loop.run(steps=4, interval_s=0)

            self.assertEqual(stats.decisions, 1)
            self.assertEqual(stats.applied, 0)
            self.assertEqual(stats.noops, 1)
            self.assertEqual(validate_decisions(path)["errors"], [])
            record = next(iter(read_decisions(path)))
            self.assertEqual(record["policy_from"], "scx_rusty")
            self.assertEqual(record["policy_to"], "scx_rusty")
            self.assertTrue(record["apply"]["noop"])
            result = replay(path, Router(RouterConfig.from_dict(
                {"policy_map": {"mixed": "scx_rusty"}}
            )))
            self.assertEqual(result.total, 1)
            self.assertEqual(result.matched, 1)

    def test_default_policy_switches_via_unload(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "decisions.jsonl"
            config = RouterConfig.from_dict(
                {"min_dwell_ms": 0, "confirm_windows": 1, "policy_map": {"mixed": "default"}}
            )
            backend = MockBackend(switch_ms=0)
            self.assertTrue(backend.apply("scx_simple", {}).ok)
            mixed = [
                Observation(ts=1_700_000_000_000 + i * 1000, util=0.55,
                            nr_running=3.5, runq_p99_us=1200)
                for i in range(2)
            ]
            loop = AgentLoop(
                backend=backend,
                observer=ListObserver(mixed),
                router=Router(config),
                log=DecisionLog(path),
                interval_ms=0,
                echo=False,
            )

            stats = loop.run(steps=2, interval_s=0)

            self.assertEqual(stats.decisions, 1)
            self.assertEqual(stats.applied, 1)
            self.assertEqual(stats.noops, 0)
            self.assertEqual(stats.failed, 0)
            self.assertEqual(backend.status().state, "disabled")
            self.assertIsNone(backend.status().ops)
            self.assertEqual(validate_decisions(path)["errors"], [])
            record = next(iter(read_decisions(path)))
            self.assertEqual(record["policy_from"], "scx_simple")
            self.assertEqual(record["policy_to"], "default")
            self.assertTrue(record["apply"]["ok"])
            self.assertFalse(record["apply"]["noop"])

    def test_default_policy_noop_when_already_disabled(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "decisions.jsonl"
            config = RouterConfig.from_dict(
                {"min_dwell_ms": 0, "confirm_windows": 1, "policy_map": {"mixed": "default"}}
            )
            observations = [
                Observation(ts=1_700_000_000_000 + i * 1000, util=0.55,
                            nr_running=3.5, runq_p99_us=1200)
                for i in range(2)
            ]
            loop = AgentLoop(
                backend=MockBackend(switch_ms=0),
                observer=ListObserver(observations),
                router=Router(config),
                log=DecisionLog(path),
                interval_ms=0,
                echo=False,
            )

            stats = loop.run(steps=2, interval_s=0)

            self.assertEqual(stats.decisions, 1)
            self.assertEqual(stats.applied, 0)
            self.assertEqual(stats.noops, 1)
            self.assertEqual(stats.failed, 0)
            self.assertEqual(validate_decisions(path)["errors"], [])
            record = next(iter(read_decisions(path)))
            self.assertEqual(record["policy_from"], "default")
            self.assertEqual(record["policy_to"], "default")
            self.assertTrue(record["apply"]["noop"])

    def test_decision_log_write_error_does_not_stop_the_loop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            loop = AgentLoop(
                backend=MockBackend(switch_ms=0),
                observer=ListObserver(
                    [Observation(ts=1_700_000_001_000, util=0.9, nr_running=6.0)]
                ),
                router=Router(RouterConfig(confirm_windows=1, min_dwell_ms=0)),
                log=cast(DecisionLog, FailingLog()),
                interval_ms=0,
                echo=False,
            )

            stats = loop.run(steps=1, interval_s=0)

            self.assertEqual(stats.decisions, 1)
            self.assertEqual(stats.applied, 1)
            self.assertEqual(stats.log_errors, 1)
            self.assertFalse(stats.degraded)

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
