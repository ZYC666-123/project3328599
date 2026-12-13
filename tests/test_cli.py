# SPDX-License-Identifier: Apache-2.0
"""CLI boundary handling: clean exits instead of tracebacks."""

from __future__ import annotations

import io
import unittest
from contextlib import redirect_stderr
from unittest import mock

from agent.cli import main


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


if __name__ == "__main__":
    unittest.main()
