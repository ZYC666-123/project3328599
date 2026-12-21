# SPDX-License-Identifier: Apache-2.0
"""SIGTERM/SIGINT stop the loop gracefully and still write run metadata."""

from __future__ import annotations

import io
import json
import os
import signal
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from agent.cli import main
from agent.models import Observation

ROOT = Path(__file__).resolve().parents[1]
PROFILE = ROOT / "config" / "profiles" / "l1.yaml"


class SignalObserver:
    def __init__(self, signum: int):
        self.signum = signum
        self.sent = False
        self.ts = 1_700_000_000_000

    def next_observation(self) -> Observation:
        if not self.sent:
            self.sent = True
            os.kill(os.getpid(), self.signum)
        self.ts += 1000
        return Observation(ts=self.ts, util=0.9, nr_running=6.0)


class TestRunLifecycle(unittest.TestCase):
    def _run_with_signal(self, signum: int) -> tuple[int, dict, str]:
        observer = SignalObserver(signum)
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "decisions.jsonl"
            summary = Path(tmp) / "agent-summary.json"
            stderr = io.StringIO()
            with mock.patch(
                "agent.cli.observer_from_profile", return_value=observer
            ):
                with redirect_stdout(io.StringIO()), redirect_stderr(stderr):
                    code = main(
                        [
                            "run",
                            "--profile",
                            str(PROFILE),
                            "--backend",
                            "mock",
                            "--steps",
                            "1000",
                            "--interval",
                            "0",
                            "--log",
                            str(log),
                            "--summary-json",
                            str(summary),
                            "--quiet",
                        ]
                    )
            data = json.loads(summary.read_text(encoding="utf-8"))
        return code, data, stderr.getvalue()

    def test_sigterm_stops_and_writes_summary(self) -> None:
        code, data, stderr = self._run_with_signal(signal.SIGTERM)

        self.assertEqual(code, 0)
        self.assertIn("stopped by SIGTERM", stderr)
        self.assertGreaterEqual(data["windows"], 1)
        self.assertLess(data["windows"], data["data_quality"]["requested_windows"])
        self.assertFalse(data["data_quality"]["reportable"])

    def test_planned_stop_without_steps_reports_actual_coverage(self) -> None:
        observer = SignalObserver(signal.SIGTERM)
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "decisions.jsonl"
            summary = Path(tmp) / "agent-summary.json"
            with mock.patch(
                "agent.cli.observer_from_profile", return_value=observer
            ):
                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    code = main(
                        [
                            "run",
                            "--profile",
                            str(PROFILE),
                            "--backend",
                            "mock",
                            "--interval",
                            "0",
                            "--log",
                            str(log),
                            "--summary-json",
                            str(summary),
                            "--quiet",
                        ]
                    )
            data = json.loads(summary.read_text(encoding="utf-8"))

        self.assertEqual(code, 0)
        dq = data["data_quality"]
        self.assertIsNone(dq["requested_windows"])
        self.assertEqual(data["windows"], dq["attempted_windows"])
        self.assertGreaterEqual(data["windows"], 1)
        self.assertEqual(dq["observed_windows"], data["windows"])
        self.assertEqual(dq["usable_windows"], data["windows"])
        self.assertEqual(dq["coverage_ratio"], 1.0)
        self.assertTrue(dq["reportable"])

    def test_sigint_stops_and_writes_summary(self) -> None:
        code, data, stderr = self._run_with_signal(signal.SIGINT)

        self.assertEqual(code, 130)
        self.assertIn("stopped by SIGINT", stderr)
        self.assertGreaterEqual(data["windows"], 1)
        self.assertLess(data["windows"], data["data_quality"]["requested_windows"])


if __name__ == "__main__":
    unittest.main()
