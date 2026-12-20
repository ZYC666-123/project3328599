# SPDX-License-Identifier: Apache-2.0
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).absolute().parents[1]
sys.path.insert(0, str(ROOT))
import rusty_window as rw


class TestWindow(unittest.TestCase):
    def test_delta(self):
        self.assertEqual(rw.deltas({"schedstat": [0, 0, 0]},
                                   {"schedstat": [280000000, 700000000, 5]}, 10**9),
                         dict(run_pct=28, wait_ms=700, slices=5))
        self.assertEqual(rw.deltas(None, {}, 1), {})
        self.assertFalse(rw.rusty("disabled", "rusty"))
        self.assertFalse(rw.rusty("enabled", "simple"))
        self.assertTrue(rw.rusty("enabled", "rusty"))
        self.assertEqual(rw.utilization({"11": (10, 2, 0, 0)}, {"11": (110, 20, 2, 4)}),
                         {"11": {"busy_pct": 80, "irq_pct": 4}})

    @unittest.skipUnless(sys.platform == "linux", "procfs")
    def test_capture(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "trial"
            cmd = [sys.executable, str(ROOT / "rusty_window.py"), "a", str(dest), "--seconds", "1"]
            subprocess.run(cmd, check=True, timeout=15)
            records = list(map(json.loads, (dest / "window.jsonl").read_text().splitlines()))
            self.assertFalse(records[0]["formal"])
            self.assertFalse(records[-1]["attempted"])
            self.assertTrue(records[-2]["per_cpu"])
            self.assertNotEqual(subprocess.run(cmd, capture_output=True).returncode, 0)

    @unittest.skipUnless(sys.platform == "linux", "procfs")
    def test_monitor_fixture(self):
        from unittest.mock import patch
        from types import SimpleNamespace
        import io
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "fixture"
            fake.write_text('#!/bin/sh\ntest "$1" = --monitor && test "$2" = 1 && echo mig=1\n')
            fake.chmod(0o700)
            out, log = io.StringIO(), io.StringIO()
            with patch.object(rw, "read", side_effect=lambda p: {"ops": "rusty", "state": "enabled"}.get(p.name)):
                rw.collect(SimpleNamespace(seconds=1, baseline="b", monitor=fake), out, log)
            self.assertIn("mig=1", log.getvalue())
