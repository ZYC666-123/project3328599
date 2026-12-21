import importlib.util
import json
from pathlib import Path
import tempfile
from typing import Any
import unittest

ROOT = Path(__file__).resolve().parents[1]


def load_module(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load module: {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


lifecycle = load_module("ace_eval_adaptive_lifecycle", ROOT / "eval" / "adaptive_lifecycle.py")


def make_summary(windows=70, observed=70, usable=70, requested=None,
                 reportable=True, failed=0, degraded=False, **overrides):
    doc = {
        "schema_version": "0.2",
        "windows": windows,
        "decisions": 1,
        "applied": 1,
        "failed": failed,
        "rollbacks": 0,
        "noops": 0,
        "degraded": degraded,
        "data_quality": {
            "verdict": "warn" if reportable else "invalid",
            "reportable": reportable,
            "reasons": [],
            "requested_windows": requested,
            "attempted_windows": windows,
            "observed_windows": observed,
            "usable_windows": usable,
        },
    }
    doc.update(overrides)
    return doc


def write_round(root: Path, summary: dict) -> Path:
    rd = root / "run-rep-1-latency"
    rd.mkdir(parents=True)
    (rd / "agent-summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return rd


class AdaptiveLifecycleTests(unittest.TestCase):
    def test_planned_sigterm_stop_with_actual_window_coverage_is_ok(self):
        with tempfile.TemporaryDirectory() as td:
            rd = write_round(Path(td), make_summary(windows=70, observed=70, usable=70))
            doc = lifecycle.evaluate(str(rd / "agent-summary.json"), True, 0, 0)
            self.assertEqual(doc["round_status"], "ok", doc)
            self.assertEqual(doc["invalid_reasons"], [])
            self.assertEqual(doc["summary_reasons"], [])
            self.assertTrue(doc["summary_ok"])
            self.assertEqual(doc["windows"], 70)
            self.assertIsNone(doc["requested_windows"])
            self.assertEqual(doc["agent_stop"], "sigterm_after_workload")
            self.assertIsNone(doc["agent_steps"])

    def test_short_throughput_planned_stop_is_ok(self):
        with tempfile.TemporaryDirectory() as td:
            rd = write_round(Path(td), make_summary(windows=20, observed=20, usable=20))
            doc = lifecycle.evaluate(str(rd / "agent-summary.json"), True, 0, 0)
            self.assertEqual(doc["round_status"], "ok", doc)

    def test_cli_writes_lifecycle_ok(self):
        with tempfile.TemporaryDirectory() as td:
            rd = write_round(Path(td), make_summary())
            rc = lifecycle.main([
                "--round-dir", str(rd), "--alive", "1",
                "--exit-code", "0", "--validate-rc", "0",
            ])
            self.assertEqual(rc, 0)
            written = json.loads((rd / "lifecycle.json").read_text(encoding="utf-8"))
            self.assertEqual(written["round"], "run-rep-1-latency")
            self.assertEqual(written["round_status"], "ok")

    def test_early_agent_exit_is_invalid(self):
        with tempfile.TemporaryDirectory() as td:
            rd = write_round(Path(td), make_summary())
            doc = lifecycle.evaluate(str(rd / "agent-summary.json"), False, 0, 0)
            self.assertEqual(doc["round_status"], "invalid")
            self.assertTrue(any("已不在运行" in r for r in doc["invalid_reasons"]), doc)

    def test_abnormal_exit_codes_are_invalid(self):
        for code, text in ((1, "failed"), (130, "interrupted")):
            with tempfile.TemporaryDirectory() as td:
                rd = write_round(Path(td), make_summary())
                doc = lifecycle.evaluate(str(rd / "agent-summary.json"), True, code, 0)
                self.assertEqual(doc["round_status"], "invalid")
                self.assertTrue(any(text in r for r in doc["invalid_reasons"]), doc)

    def test_validate_failure_is_invalid(self):
        with tempfile.TemporaryDirectory() as td:
            rd = write_round(Path(td), make_summary())
            doc = lifecycle.evaluate(str(rd / "agent-summary.json"), True, 0, 1)
            self.assertEqual(doc["round_status"], "invalid")
            self.assertTrue(any("validate decisions" in r for r in doc["invalid_reasons"]), doc)

    def test_missing_observations_are_invalid(self):
        cases = [
            make_summary(windows=70, observed=0, usable=0, reportable=False),
            make_summary(windows=70, observed=20, usable=20, reportable=True),
            make_summary(windows=70, observed=70, usable=10, reportable=True),
        ]
        for summary in cases:
            with tempfile.TemporaryDirectory() as td:
                rd = write_round(Path(td), summary)
                doc = lifecycle.evaluate(str(rd / "agent-summary.json"), True, 0, 0)
                self.assertEqual(doc["round_status"], "invalid", doc)
                joined = " ".join(doc["invalid_reasons"])
                self.assertTrue("observed_windows" in joined or "usable_windows" in joined, doc)

    def test_failed_degraded_or_unreportable_summary_is_invalid(self):
        cases = [
            make_summary(reportable=False),
            make_summary(failed=1),
            make_summary(degraded=True),
        ]
        for summary in cases:
            with tempfile.TemporaryDirectory() as td:
                rd = write_round(Path(td), summary)
                doc = lifecycle.evaluate(str(rd / "agent-summary.json"), True, 0, 0)
                self.assertEqual(doc["round_status"], "invalid", doc)

    def test_explicit_step_budget_stop_is_rejected_in_planned_mode(self):
        with tempfile.TemporaryDirectory() as td:
            rd = write_round(Path(td), make_summary(windows=70, requested=80))
            doc = lifecycle.evaluate(str(rd / "agent-summary.json"), True, 0, 0)
            self.assertEqual(doc["round_status"], "invalid")
            self.assertTrue(any("requested_windows" in r for r in doc["invalid_reasons"]), doc)

    def test_missing_summary_is_invalid(self):
        with tempfile.TemporaryDirectory() as td:
            doc = lifecycle.evaluate(str(Path(td) / "agent-summary.json"), True, 0, 0)
            self.assertEqual(doc["round_status"], "invalid")
            self.assertFalse(doc["summary_ok"])


if __name__ == "__main__":
    unittest.main()
