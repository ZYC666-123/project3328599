# SPDX-License-Identifier: Apache-2.0
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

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

    def test_drain_past_repeated_stalls_and_overrun(self):
        out, errors = io.StringIO(), []
        messages = [BrokenPipeError(ab.errno.EPIPE, "overrun"),
                    b"runnable task stall\n", b"failed to run for 12s\n"]
        messages += [b"frame\n"] * 530 + [b"end of dump\n", BlockingIOError()]
        with patch.object(ab.os, "read", side_effect=messages):
            ab.drain_kernel(1, out, errors)
        self.assertIn("kernel log overrun", errors)
        self.assertTrue(any("stall" in e for e in errors))
        self.assertTrue(out.getvalue().endswith("end of dump\n"))
        self.assertEqual(out.getvalue().count("frame"), 530)

    def test_stall_cleanup_with_failed_after_check(self):
        children = []
        stopped = []

        def launch(cmd, **kwargs):
            proc = Mock(pid=len(children)+1, stdout=None)
            proc.poll.return_value = None
            children.append(proc)
            return proc

        def guard(fd, log):
            if len(children) >= 6:
                log.write("runnable task stall\n")
                raise RuntimeError("initial stall")

        def stop(proc):
            stopped.append(proc.pid)
            proc.poll.return_value = 0

        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "B"
            with patch.object(ab.sp, "Popen", side_effect=launch), \
                    patch.object(ab, "stop", side_effect=stop), \
                    patch.object(ab.socket, "socket") as sock, \
                    patch.object(ab, "check_mask"), \
                    patch.object(ab, "kernel_lines", side_effect=guard), \
                    patch.object(ab, "state", side_effect=lambda: ("enabled", "rusty")
                                 if len(children) >= 3 else ("disabled", "")), \
                    patch.object(ab, "identity", side_effect=RuntimeError("after failed")), \
                    patch.object(ab.os, "read", side_effect=[b"trace tail\n", BlockingIOError()]), \
                    patch.object(Path, "read_text", return_value="1"):
                conn = sock.return_value.__enter__.return_value
                conn.connect_ex.return_value = 0
                conn.getpeername.return_value = ("127.0.0.1", 6379)
                with self.assertRaisesRegex(RuntimeError, "initial stall"):
                    ab.trial(folder, True, 1, {"no_turbo": "1"})
            events = list(map(json.loads, (folder/"state.jsonl").read_text().splitlines()))
            ids = {e["name"]: e["pid"] for e in events if "argv" in e}
            self.assertLess(stopped.index(ids["sampler"]), stopped.index(ids["scheduler"]))
            self.assertIn("trace tail", (folder/"kernel.log").read_text())
            self.assertIn("after failed", (folder/"result.json").read_text())
