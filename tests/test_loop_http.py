# SPDX-License-Identifier: Apache-2.0
"""Full loop over the Unix-socket HTTP backend (the L1 integration path)."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from agent.backend import HttpBackend
from agent.decisions import DecisionLog, replay
from agent.loop import AgentLoop
from agent.observer import SimulatedObserver
from agent.router import Router
from tests.contract.fake_policy_service import FakePolicyService


class TestLoopOverHttp(unittest.TestCase):
    def test_loop_drives_policy_service(self) -> None:
        service = FakePolicyService()
        service.start()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                log = DecisionLog(Path(tmp) / "decisions.jsonl")
                loop = AgentLoop(
                    backend=HttpBackend(f"unix://{service.path}", timeout=2.0),
                    observer=SimulatedObserver(start_ts=1_700_000_000_000),
                    router=Router(),
                    log=log,
                    interval_ms=0,
                    echo=False,
                )
                stats = loop.run(steps=30, interval_s=0)
                self.assertEqual(stats.decisions, 5)
                self.assertEqual(stats.applied, 5)
                self.assertEqual(stats.failed, 0)
                self.assertFalse(stats.degraded)
                result = replay(log.path, Router())
                self.assertEqual(result.matched, result.total)
        finally:
            service.close()


if __name__ == "__main__":
    unittest.main()
