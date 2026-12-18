import importlib.util
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


latency = load_module("ace_run_latency", ROOT / "eval" / "workloads" / "run_latency.py")
emit = load_module("ace_eval_emit", ROOT / "eval" / "workloads" / "_emit.py")


class EvalLatencyMetricsTests(unittest.TestCase):
    def test_parse_wrk2_socket_timeout_and_non2xx(self):
        stdout = """
  Latency  Percentile  TotalCount  1/(1-Percentile)
  1.000    0.500000    100       2.00
  2.000    0.990000    198       100.00
  3.000    0.999000    199       1000.00
  Non-2xx or 3xx responses: 3
  Socket errors: connect 1, read 2, write 0, timeout 7
  150000 requests in 60.00s, 10.00MB read
"""
        parsed = latency.parse_wrk2(stdout)
        self.assertEqual(parsed["requests"], 150000)
        self.assertEqual(parsed["non2xx"], 3)
        self.assertEqual(parsed["socket_timeout_count"], 7)
        self.assertEqual(parsed["p50_us"], 1000.0)
        self.assertEqual(parsed["p99_us"], 2000.0)
        self.assertEqual(parsed["p999_us"], 3000.0)

    def test_parse_wrk2_missing_socket_errors_defaults_zero(self):
        stdout = """
  Non-2xx or 3xx responses: 0
  10 requests in 1.00s, 1.00MB read
"""
        parsed = latency.parse_wrk2(stdout)
        self.assertEqual(parsed["socket_timeout_count"], 0)
        self.assertEqual(parsed["non2xx"], 0)

    def test_latency_metric_fields_use_error_rate_not_timeout_rate(self):
        fields = emit.METRIC_FIELDS["latency"]
        self.assertIn("error_rate", fields)
        self.assertIn("socket_timeout_count", fields)
        self.assertNotIn("timeout_rate", fields)


if __name__ == "__main__":
    unittest.main()
