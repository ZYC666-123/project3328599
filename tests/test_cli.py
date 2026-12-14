# SPDX-License-Identifier: Apache-2.0
"""CLI boundary handling: clean exits instead of tracebacks."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from agent.cli import _parse_inputs, main

ROOT = Path(__file__).resolve().parents[1]
PROFILE = ROOT / "config" / "profiles" / "l1.yaml"


class TestCliErrors(unittest.TestCase):
    def test_scalar_params_are_rejected(self) -> None:
        with redirect_stderr(io.StringIO()) as err:
            code = main(["apply", "scx_simple", "--params", "5"])
        self.assertEqual(code, 2)
        self.assertIn("JSON object", err.getvalue())

    def test_os_error_exits_cleanly(self) -> None:
        with mock.patch("agent.cli._cmd_status", side_effect=OSError("disk gone")):
            with redirect_stderr(io.StringIO()) as err:
                code = main(["status"])
        self.assertEqual(code, 2)
        self.assertIn("disk gone", err.getvalue())

    def test_keyboard_interrupt_exits_130(self) -> None:
        with mock.patch("agent.cli._cmd_status", side_effect=KeyboardInterrupt):
            with redirect_stderr(io.StringIO()) as err:
                code = main(["status"])
        self.assertEqual(code, 130)
        self.assertIn("interrupted", err.getvalue())


class TestSkillInputs(unittest.TestCase):
    def test_inputs_keep_json_scalars(self) -> None:
        self.assertEqual(
            _parse_inputs(["path=ace.slice", "cpu_weight=200", "enabled=true"]),
            {"path": "ace.slice", "cpu_weight": 200, "enabled": True},
        )


class TestReplayCli(unittest.TestCase):
    def test_compare_class_ignores_policy_mismatch(self) -> None:
        record = {
            "ts": 1_796_000_000_000,
            "trigger": "router",
            "load_class_from": "mixed",
            "load_class_to": "throughput",
            "policy_from": "scx_bpfland",
            "policy_to": "scx_ace",
            "reason": "util=0.91 nr_running=6.3",
            "confidence": 0.9,
            "confirm_windows": 2,
            "dwell_ms": 3200,
            "apply": {"ok": True, "noop": False, "switch_ms": 100},
            "fallback": False,
            "degraded": False,
            "features": {
                "ts": 1_796_000_000_000,
                "window_ms": 1000,
                "util": 0.91,
                "nr_running": 6.3,
                "runq_p99_us": 700,
                "wakeup_rate": 1400,
                "ctx_switch_rate": 10500,
                "psi_cpu_some": 0.61,
                "psi_io_some": 0.04,
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "decisions.jsonl"
            path.write_text(json.dumps(record) + "\n", encoding="utf-8")

            with redirect_stdout(io.StringIO()):
                policy_code = main(
                    ["replay", str(path), "--profile", str(PROFILE)]
                )
                class_code = main(
                    [
                        "replay",
                        str(path),
                        "--profile",
                        str(PROFILE),
                        "--compare",
                        "class",
                    ]
                )

        self.assertEqual(policy_code, 1)
        self.assertEqual(class_code, 0)


if __name__ == "__main__":
    unittest.main()
