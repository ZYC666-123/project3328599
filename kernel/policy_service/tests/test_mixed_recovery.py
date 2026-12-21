import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mixed_ab as ab


class RecoveryTests(unittest.TestCase):
    def test_topology(self):
        with tempfile.TemporaryDirectory() as d:
            for i in range(4):
                path = Path(d, "cpu%d/topology/thread_siblings_list" % i)
                path.parent.mkdir(parents=True)
                path.write_text("0-1" if i < 2 else "2-3")
            self.assertEqual(ab.placement("0-1", "2-3", Path(d))["server"], "0-1")
            for pair in [("0", "1"), ("0", "0"), ("16", "0"), ("", "1"), ("0", None)]:
                with self.assertRaises(RuntimeError):
                    ab.placement(*pair, root=Path(d))

    def test_after(self):
        helper = RuntimeError("existing scx_ops_enable_helper")
        for error, count, ok in [(helper, 2, True), (helper, 21, False),
                                 (RuntimeError("existing scx_rusty"), 1, False)]:
            with tempfile.TemporaryDirectory() as d, patch.object(ab.time, "sleep"), \
                    patch.object(ab, "state", return_value=("disabled", "")), \
                    patch.object(ab, "identity", side_effect=[error, {}] if ok else [error]*count) as read:
                if ok:
                    ab.recovery(Path(d), {}, Mock())
                else:
                    with self.assertRaises(RuntimeError):
                        ab.recovery(Path(d), {}, Mock())
                self.assertEqual(read.call_count, count)
                data = json.loads(Path(d, "after.json").read_text())
                self.assertTrue(data == {} if ok else data["verified"] is False)

    def test_persistent_helper_requires_kernel_flag(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            task = root / "2050"
            task.mkdir()
            comm, status = task / "comm", task / "status"
            comm.write_text("scx_ops_enable_helper\n")
            status.write_text("Name:\tscx_ops_enable_helper\nKthread:\t1\n")
            ab.check_processes(root)
            for invalid in ("", "Kthread:\t0", "Kthread:\t10", "Kthread: 1\nKthread: 0"):
                status.write_text(invalid)
                with self.assertRaisesRegex(RuntimeError, "existing scx_ops_enable_helper"):
                    ab.check_processes(root)
            status.write_text("Kthread:\t1\n")
            for other in ("scx_rusty", "scx_ops_enable_helper2", "redis-server", "sysbench"):
                comm.write_text(other + "\n")
                with self.assertRaisesRegex(RuntimeError, "existing " + other):
                    ab.check_processes(root)
            comm.write_text("scx_ops_enable_helper\n")
            status.unlink()
            with self.assertRaises(FileNotFoundError):
                ab.check_processes(root)
