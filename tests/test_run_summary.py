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
    def test_run_writes_summary_next_to_log_by_default(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "run-01" / "decisions.jsonl"
            with redirect_stdout(io.StringIO()):
                code = main(
                    [
                        "run",
                        "--profile",
                        str(PROFILE),
                        "--backend",
                        "mock",
                        "--steps",
                        "5",
                        "--interval",
                        "0",
                        "--log",
                        str(log),
                        "--quiet",
                    ]
                )

            self.assertEqual(code, 0)
            summary = log.parent / "agent-summary.json"
            self.assertTrue(summary.exists())
            data = json.loads(summary.read_text(encoding="utf-8"))
            self.assertEqual(data["decisions_log"], str(log))
            self.assertEqual(data["windows"], 5)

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
            self.assertEqual(data["schema_version"], "0.2")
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

            quality = data["data_quality"]
            self.assertEqual(quality["verdict"], "ok")
            self.assertTrue(quality["reportable"])
            self.assertEqual(quality["reasons"], [])
            self.assertEqual(quality["requested_windows"], 30)
            self.assertEqual(quality["attempted_windows"], 30)
            self.assertEqual(quality["observed_windows"], 30)
            self.assertEqual(quality["usable_windows"], 30)
            self.assertEqual(quality["coverage_ratio"], 1.0)
            self.assertEqual(quality["usable_ratio"], 1.0)
            self.assertEqual(quality["empty_windows"], 0)
            self.assertEqual(quality["switching_windows"], 0)
            self.assertEqual(quality["ts_regressions"], 0)
            self.assertEqual(quality["duplicate_ts"], 0)
            self.assertEqual(quality["ts_gaps"], 0)
            self.assertIsNone(quality["source"])

            with redirect_stdout(io.StringIO()):
                code = main(["validate", "decisions", str(log)])
            self.assertEqual(code, 0)


if __name__ == "__main__":
    unittest.main()
