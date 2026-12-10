# SPDX-License-Identifier: Apache-2.0
"""End-to-end loop, fallback/degraded behavior, and decision replay."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from agent.backend import MockBackend
from agent.decisions import DecisionLog, read_decisions, replay
from agent.loop import AgentLoop
from agent.observer import SimulatedObserver
from agent.router import Router, RouterConfig

START_TS = 1_700_000_000_000


class RecordingDegradation:
    def __init__(self) -> None:
        self.calls = 0

    def apply(self) -> dict:
        self.calls += 1
        return {
            "ok": True,
            "applied": True,
            "path": "ace.slice",
            "writes": {"cpu.weight": "100"},
        }


def run_demo(tmp: str, steps: int = 30) -> tuple:
    log = DecisionLog(Path(tmp) / "decisions.jsonl")
    loop = AgentLoop(
        backend=MockBackend(switch_ms=0),
        observer=SimulatedObserver(start_ts=START_TS),
        router=Router(),
        log=log,
        interval_ms=0,
        echo=False,
    )
    stats = loop.run(steps=steps, interval_s=0)
    return stats, log.path


class TestAgentLoop(unittest.TestCase):
    def test_loop_switches_across_load_phases(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            stats, path = run_demo(tmp)
            self.assertEqual(stats.windows, 30)
            self.assertEqual(stats.decisions, 5)
            self.assertEqual(stats.failed, 0)
            self.assertEqual(stats.rollbacks, 0)
            self.assertFalse(stats.degraded)
            policies = [record["policy_to"] for record in read_decisions(path)]
            self.assertEqual(
                policies,
                ["scx_simple", "scx_lavd", "scx_rusty", "scx_bpfland", "scx_simple"],
            )

    def test_watchdog_fallback_enters_degraded_mode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            backend = MockBackend(switch_ms=0)
            backend.inject_fallback()
            degradation = RecordingDegradation()
            log = DecisionLog(Path(tmp) / "fallback.jsonl")
            loop = AgentLoop(
                backend=backend,
                observer=SimulatedObserver(start_ts=START_TS),
                router=Router(),
                log=log,
                interval_ms=0,
                echo=False,
                degradation=degradation,
            )
            stats = loop.run(steps=5, interval_s=0)
            self.assertTrue(stats.degraded)
            self.assertEqual(stats.decisions, 0)
            self.assertEqual(degradation.calls, 1)
            records = list(read_decisions(log.path))
            event = next(record for record in records if record["trigger"] == "fallback")
            self.assertTrue(event["degradation"]["applied"])

    def test_unsupported_kernel_degrades_without_crashing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log = DecisionLog(Path(tmp) / "degraded.jsonl")
            loop = AgentLoop(
                backend=MockBackend(supported=False, switch_ms=0),
                observer=SimulatedObserver(start_ts=START_TS),
                router=Router(),
                log=log,
                interval_ms=0,
                echo=False,
            )
            stats = loop.run(steps=6, interval_s=0)
            self.assertTrue(stats.degraded)
            self.assertGreaterEqual(stats.failed, 1)
            records = list(read_decisions(log.path))
            self.assertTrue(any(record["trigger"] == "degraded" for record in records))


class TestReplay(unittest.TestCase):
    def test_replay_reproduces_every_decision(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            stats, path = run_demo(tmp)
            result = replay(path, Router())
            self.assertEqual(result.total, stats.decisions)
            self.assertEqual(result.matched, stats.decisions)
            self.assertEqual(result.mismatches, [])
            self.assertTrue(result.ok)

    def test_replay_detects_config_drift(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _, path = run_demo(tmp)
            drifted = RouterConfig()
            drifted.policy_map["latency"] = "scx_rusty"
            result = replay(path, Router(drifted))
            self.assertTrue(result.mismatches)
            self.assertLess(result.matched, result.total)


if __name__ == "__main__":
    unittest.main()
