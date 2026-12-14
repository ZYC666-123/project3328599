# SPDX-License-Identifier: Apache-2.0
"""Machine-readable run summary consumed by the eval harness."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from agent.cli import main

ROOT = Path(__file__).resolve().parents[1]
PROFILE = ROOT / "config" / "profiles" / "l1.yaml"


class TestRunSummary(unittest.TestCase):
    def test_run_writes_summary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "decisions.jsonl"
            summary = Path(tmp) / "nested" / "agent-summary.json"
            with redirect_stdout(io.StringIO()):
                code = main(
                    [
                        "run",
                        "--profile",
                        str(PROFILE),
                        "--backend",
                        "mock",
                        "--steps",
                        "30",
                        "--interval",
                        "0",
                        "--log",
                        str(log),
                        "--summary-json",
                        str(summary),
                        "--quiet",
                    ]
                )

            self.assertEqual(code, 0)
            data = json.loads(summary.read_text(encoding="utf-8"))
            self.assertEqual(data["schema_version"], "0.1")
            self.assertEqual(data["profile"], str(PROFILE))
            self.assertEqual(data["backend"], "mock")
            self.assertEqual(data["observer"], "simulated")
            self.assertEqual(data["decisions_log"], str(log))
            self.assertEqual(data["windows"], 30)
            self.assertEqual(data["decisions"], 5)
            self.assertEqual(data["applied"], 5)
            self.assertEqual(data["failed"], 0)
            self.assertEqual(data["rollbacks"], 0)
            self.assertEqual(data["noops"], 0)
            self.assertEqual(data["learning_updates"], 0)
            self.assertFalse(data["degraded"])
            self.assertLessEqual(data["started_ts"], data["finished_ts"])
            self.assertGreaterEqual(data["duration_ms"], 0)

            with redirect_stdout(io.StringIO()):
                code = main(["validate", "decisions", str(log)])
            self.assertEqual(code, 0)


if __name__ == "__main__":
    unittest.main()
