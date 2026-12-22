# SPDX-License-Identifier: Apache-2.0
import sys
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "observer"))
import mixed_ab as ab
import workload_metrics as wm
import check_unload as check


class MetricsTests(unittest.TestCase):
    def test_fragmented_redis(self):
        chunks = [{"received_ns": i*250000000, "text": line} for i, line in enumerate([
            "GET: rps=0 x\rGET: r", "ps=100 x\r", "GET: rps=200 x\r",
            "GET: 150 requests per second, p50=0.251 msec\n"])]
        rows = list(wm.redis_windows([(500, 500), (750, 250)], chunks))
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["throughput_req_s"], 150)
        self.assertIsNone(rows[0]["latency_p50_us"])
        self.assertEqual(rows[1]["latency_p50_us"], 251)
        self.assertEqual(rows[1]["scope"], "operation")

    def test_request_boundaries(self):
        items = [dict(completed_ns=i*10000000, operation="HTTP", latency_us=i)
                 for i in range(102)]
        x, y = wm.request_windows([(1000, 1000), (2000, 1000)], items)
        self.assertEqual((x["requests"], x["latency_p50_us"], x["latency_p99_us"]), (100, 50, 99))
        self.assertEqual(y["requests"], 1)

    def test_wrk_summary_only(self):
        data = "0.100 0.500000 5 2.0\n0.500 0.990000 10 100.0\n10 requests in 1s\nRequests/sec: 10.0"
        m = wm.http_summary(data, 1000, 1000)
        self.assertEqual((m["scope"], m["latency_p99_us"]), ("run", 500))

    def test_reject_invalid_bounds(self):
        with self.assertRaises(ValueError):
            list(wm.bounds([dict(ts=1000, window_ms=900), dict(ts=1400, window_ms=900)]))

    def test_default_pools(self):
        result = dict(completed=[])
        plan = dict(server="0-7", client="8-15", background="8-15")
        with patch.object(ab, "snapshot", side_effect=lambda p, c: dict(placement=p)), \
                patch.object(ab, "trial") as trial:
            ab.sequence(Path("."), 1, dict(placement=plan), result)
        self.assertEqual(result["completed"], ["shared", "isolated"])
        self.assertEqual([c.args[1] for c in trial.call_args_list], [False, False])
        self.assertNotIn("background", trial.call_args_list[0].args[3]["placement"])
        self.assertEqual(trial.call_args_list[1].args[3]["placement"]["background"], "8-15")

    def test_external_busy(self):
        service = Mock()
        service.unload.return_value = {"ok": False, "error": {"code": "E_BUSY"}}
        check.verify("external", service, lambda: ("enabled", "rusty"))
        service.unload.return_value = {"ok": True}
        with self.assertRaises(RuntimeError):
            check.verify("external", service, lambda: ("enabled", "rusty"))

    def test_fallback_retained(self):
        service = Mock()
        service.status.return_value = dict(state="disabled", ops=None, fallback=True)
        service.unload.return_value = {"ok": True}
        check.verify("fallback", service, lambda: ("disabled", ""))
        service.status.return_value["fallback"] = False
        with self.assertRaises(RuntimeError):
            check.verify("fallback", service, lambda: ("disabled", ""))
        service.unload.assert_called_once()
