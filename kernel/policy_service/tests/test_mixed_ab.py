# SPDX-License-Identifier: Apache-2.0
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).absolute().parents[1]
sys.path.insert(0, str(ROOT))
import mixed_ab as ab


class MixedTests(unittest.TestCase):
    def test_no_retry(self):
        for failure, expected in [(1, []), (2, ["A"]), (0, ["A", "B"])]:
            result = dict(completed=[], status="BLOCKED")
            with patch.object(ab, "identity", return_value={}), patch.object(ab, "trial") as run:
                if failure:
                    run.side_effect = [None]*(failure-1) + [RuntimeError("stall")]
                    with self.assertRaises(RuntimeError):
                        ab.sequence(ROOT, 1, {}, result)
                else:
                    ab.sequence(ROOT, 1, {}, result)
                self.assertEqual(result["completed"], expected)
                self.assertEqual(run.call_count, failure or 2)
                self.assertEqual(result["status"], "BLOCKED" if failure else "DIAGNOSTIC_ONLY")

    def test_kernel_and_state(self):
        out = io.StringIO()
        with patch.object(ab.os, "read", return_value=b"rusty disabled (runnable task stall)"):
            with self.assertRaises(RuntimeError):
                ab.kernel_lines(1, out)
        self.assertIn("stall", out.getvalue())
        ab.check_policy(("enabled", "rusty"), True)
        ab.check_policy(("disabled", ""), False)
        for state in [("disabled", ""), ("enabled", "simple")]:
            with self.assertRaises(RuntimeError):
                ab.check_policy(state, True)

    def test_affinity(self):
        self.assertEqual((ab.ALL, ab.CLIENT), ("0-15", "0-9,12-15"))
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            log = folder/"rusty.log"
            log.write_text("mig=0")
            for mask in (ab.CLIENT, ab.ALL):
                (folder/"window.jsonl").write_text(json.dumps(dict(
                    state="enabled", ops="rusty", threads=[
                        dict(pid=1, allowed=ab.ALL), dict(pid=2, allowed=mask)])))
                if mask == ab.CLIENT:
                    ab.verify_samples(folder, 1, 2, True, log)
                else:
                    with self.assertRaises(RuntimeError):
                        ab.verify_samples(folder, 1, 2, True, log)

    @unittest.skipUnless(sys.platform == "linux", "Linux procfs")
    def test_isolated_sampler(self):
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run([sys.executable, "-I", "-S", "-c",
                "import sys;sys.path.insert(0,sys.argv.pop(1));import rusty_window;rusty_window.main()",
                str(ROOT), "a", tmp+"/run", "--seconds", "1"], check=True, timeout=10)
            self.assertTrue((Path(tmp)/"run/window.jsonl").is_file())
