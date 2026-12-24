# SPDX-License-Identifier: Apache-2.0
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from verify_lavd_stop import verify


class StopEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.events = [dict(event=name, service_pid=7, pid=12, policy="scx_lavd")
                       for name in ("spawn", "registered", "stop_requested", "term_wait",
                                    "stop_result", "unload_confirmed")]
        self.events[2].update(reason="unload", exit_before=None, budget_s=2)
        self.events[3].update(grace_s=1.6)
        self.events[4].update(exit_code=0, reaped=True, detached=True, elapsed_ms=1265)
        self.events[5].update(pid=None, policy=None, fallback=False, state="disabled", ops=None)

    def test_clean(self):
        self.assertTrue(verify(self.events, 7)["graceful"])

    def test_no_kill_even_if_returncode_zero(self):
        self.events.insert(4, dict(event="kill_requested", service_pid=7))
        self.assertRaises(ValueError, verify, self.events, 7)

    def test_bad_evidence(self):
        for i, key, value in [(4, "exit_code", -9), (4, "exit_code", -15), (4, "exit_code", 1),
                              (4, "reaped", False), (4, "detached", False), (5, "fallback", True),
                              (4, "pid", 13), (1, "service_pid", 8), (2, "exit_before", 0)]:
            with self.subTest(key=key, value=value):
                events = [e.copy() for e in self.events]
                events[i][key] = value
                self.assertRaises(ValueError, verify, events, 7)

    def test_missing_or_duplicate(self):
        self.assertRaises(ValueError, verify, self.events[:-1], 7)
        self.assertRaises(ValueError, verify, self.events * 2, 7)
