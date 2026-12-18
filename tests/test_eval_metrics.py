import contextlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import types
import unittest

ROOT = Path(__file__).resolve().parents[1]


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


latency = load_module("ace_run_latency", ROOT / "eval" / "workloads" / "run_latency.py")
emit = load_module("ace_eval_emit", ROOT / "eval" / "workloads" / "_emit.py")
summarize = load_module("ace_eval_summarize", ROOT / "eval" / "summarize.py")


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



def _write_json(path, doc):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc), encoding="utf-8")


def _agent_summary(windows=10, requested=10, reportable=True, failed=0,
                   degraded=False, **overrides):
    doc = {
        "schema_version": "0.2",
        "windows": windows,
        "decisions": 1,
        "applied": 1,
        "failed": failed,
        "rollbacks": 0,
        "degraded": degraded,
        "data_quality": {
            "verdict": "ok",
            "reasons": [],
            "reportable": reportable,
            "requested_windows": requested,
        },
    }
    doc.update(overrides)
    return doc


class EvalAdaptiveLifecycleSummaryTests(unittest.TestCase):
    def test_scan_and_judge_round_with_ok_lifecycle(self):
        with tempfile.TemporaryDirectory() as td:
            rd = Path(td) / "run-rep-1-latency"
            _write_json(rd / "agent-summary.json", _agent_summary())
            _write_json(rd / "lifecycle.json", {
                "round_status": "ok",
                "agent_alive_at_workload_end": True,
                "agent_exit_code": 0,
                "exit_status": "ok",
                "validate_decisions_exit_code": 0,
                "invalid_reasons": [],
            })
            rounds = summarize.scan_agent_rounds(td)
            self.assertEqual(len(rounds), 1)
            item = rounds[0]
            self.assertEqual(item["round"], "run-rep-1-latency")
            self.assertTrue(item.get("lifecycle_found"))
            self.assertEqual(item["lifecycle_status"], "ok")
            self.assertEqual(summarize.judge_round(item), [])

    def test_lifecycle_invalid_marks_round_invalid(self):
        with tempfile.TemporaryDirectory() as td:
            rd = Path(td) / "run-rep-1-latency"
            _write_json(rd / "agent-summary.json", _agent_summary())
            _write_json(rd / "lifecycle.json", {
                "round_status": "invalid",
                "agent_alive_at_workload_end": False,
                "agent_exit_code": 1,
                "exit_status": "failed",
                "validate_decisions_exit_code": 0,
                "invalid_reasons": ["Agent 在 workload 结束时已不在运行"],
            })
            item = summarize.scan_agent_rounds(td)[0]
            reasons = summarize.judge_round(item)
            self.assertTrue(any("lifecycle:" in r for r in reasons), reasons)

    def test_judge_round_requires_exact_requested_windows(self):
        item = summarize._round_item_from_doc(
            "run-rep-1-latency", _agent_summary(windows=11, requested=10))
        reasons = summarize.judge_round(item)
        self.assertTrue(any("!= requested" in r for r in reasons), reasons)

    def test_summary_excludes_invalid_adaptive_round_from_means(self):
        with tempfile.TemporaryDirectory() as td:
            for rep, value in ((1, 10.0), (2, 20.0)):
                _write_json(Path(td) / "raw" / ("rep-%d.json" % rep), {
                    "schema_version": "0.2", "rep": rep,
                    "profile": "l2-bare", "baseline": "b", "mode": "real",
                    "cpuset": "0", "measured": True,
                    "workloads": {"latency": {"metrics": {"p50_us": value}}},
                })
            valid = Path(td) / "run-rep-1-latency"
            _write_json(valid / "agent-summary.json", _agent_summary())
            _write_json(valid / "lifecycle.json", {
                "round_status": "ok", "agent_alive_at_workload_end": True,
                "agent_exit_code": 0, "exit_status": "ok",
                "validate_decisions_exit_code": 0, "invalid_reasons": [],
            })
            invalid = Path(td) / "run-rep-2-latency"
            _write_json(invalid / "agent-summary.json", _agent_summary(applied=2))
            _write_json(invalid / "lifecycle.json", {
                "round_status": "invalid", "agent_alive_at_workload_end": False,
                "agent_exit_code": 1, "exit_status": "failed",
                "validate_decisions_exit_code": 0,
                "invalid_reasons": ["Agent 在 workload 结束时已不在运行"],
            })
            args = types.SimpleNamespace(
                dir=td, reps=2, adaptive=1, cpuset="0",
                fixed_applied="true", fixed_notes="", decisions_valid=0,
                workload="latency", appendix=0,
            )
            with contextlib.redirect_stdout(io.StringIO()):
                rc = summarize.cmd_summary(args)
            self.assertEqual(rc, 0)
            doc = json.loads((Path(td) / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(doc["reps_excluded_invalid"], [2])
            self.assertEqual(doc["metrics"]["latency.p50_us"]["n"], 1)
            self.assertEqual(doc["metrics"]["latency.p50_us"]["values"], [10.0])
            self.assertEqual(doc["agent_invalid_rounds"], ["run-rep-2-latency"])
            self.assertEqual(doc["switch_count"], 1)
            self.assertIs(doc["agent_reportable"], False)

    def test_summary_marks_baseline_c_as_appendix(self):
        with tempfile.TemporaryDirectory() as td:
            raw = Path(td) / "raw" / "rep-1.json"
            _write_json(raw, {
                "schema_version": "0.2",
                "rep": 1,
                "profile": "l2-vm",
                "baseline": "c",
                "mode": "skeleton",
                "cpuset": "0",
                "measured": False,
                "workloads": {"latency": {"metrics": {}}},
            })
            args = types.SimpleNamespace(
                dir=td, reps=1, adaptive=0, cpuset="0",
                fixed_applied="true", fixed_notes="", decisions_valid=None,
                workload="latency", appendix=0,
            )
            with contextlib.redirect_stdout(io.StringIO()):
                rc = summarize.cmd_summary(args)
            self.assertEqual(rc, 0)
            doc = json.loads((Path(td) / "summary.json").read_text(encoding="utf-8"))
            self.assertIs(doc.get("appendix"), True)

if __name__ == "__main__":
    unittest.main()
