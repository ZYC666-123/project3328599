import contextlib
import importlib.util
import io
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


compare = load_module("ace_eval_compare_results", ROOT / "eval" / "compare_results.py")

POLICY = {"a": "a-eevdf", "b": "b-scx_rusty", "adaptive": "adaptive"}
BASE_METRIC = {"latency": "p99_us", "throughput": "duration_s", "mixed": "throughput_eps"}


def make_fingerprint(mode="a", **overrides):
    data = {
        "kernel": "6.12.119-200.oe2403sp3.x86_64",
        "distro": "openEuler 24.03 (LTS-SP3)",
        "cpuset": "0-15",
        "profile": "l2-bare",
        "policy_or_adaptive": POLICY[mode],
        "cpu_count_logical": 32,
        "cpu_governor": "performance",
        "cpu_turbo": "off",
        "kernel_cmdline": "BOOT_IMAGE=/vmlinuz",
        "system_state": {"sched_ext_state": "disabled"},
        "tool_versions": {"nginx": "1.24"},
        "nginx_config": {"worker_processes": "1"},
        "mixed_placement": {
            "sysbench_cpus": "0-15",
            "redis_server_cpus": "0-7",
            "redis_client_cpus": "8-15",
        },
    }
    data.update(overrides)
    return data


def make_summary(workload, mode, median=100.0, iqr=5.0, reps=5, **overrides):
    metric = BASE_METRIC[workload]
    data = {
        "schema_version": "0.2",
        "status": "measured",
        "measured": True,
        "workload": workload,
        "profile": "l2-bare",
        "baseline": "a" if mode == "a" else "b",
        "appendix": False,
        "cpuset": "0-15",
        "fixed_vars": {"applied": "true", "notes": None},
        "reps_expected": reps,
        "reps_found": reps,
        "reps_excluded_invalid": [],
        "metrics": {
            "%s.%s" % (workload, metric): {
                "median": median, "iqr": iqr, "n": reps, "values": [median] * reps,
            },
        },
        "metric_labels": {},
        "switch_count": None,
        "degradation_rate": None,
        "degraded": None,
        "failed": None,
        "agent_data_quality": None,
        "agent_data_quality_reasons": [],
        "agent_invalid_rounds": [],
    }
    if mode == "adaptive":
        data.update({
            "reportable": True,
            "degraded": False,
            "failed": 0,
            "switch_count": 2,
            "degradation_rate": 0.0,
            "agent_data_quality": "ok",
        })
    data.update(overrides)
    return data


def write_result(root, workload, mode, median=100.0, iqr=5.0, fp=None, suffix="",
                 **summary_overrides):
    name = "20261220-000000-l2-bare-%s-%s%s" % (workload, POLICY[mode], suffix)
    path = Path(root) / name
    path.mkdir(parents=True)
    (path / "summary.json").write_text(
        json.dumps(make_summary(workload, mode, median=median, iqr=iqr, **summary_overrides),
                   ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (path / "env-fingerprint.json").write_text(
        json.dumps(fp if fp is not None else make_fingerprint(mode),
                   ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def write_complete_matrix(root):
    values = {
        ("latency", "a"): (100.0, 5.0),
        ("latency", "b"): (80.0, 6.0),
        ("latency", "adaptive"): (70.0, 4.0),
        ("throughput", "a"): (10.0, 0.2),
        ("throughput", "b"): (12.0, 0.3),
        ("throughput", "adaptive"): (9.0, 0.1),
        ("mixed", "a"): (1000.0, 20.0),
        ("mixed", "b"): (800.0, 30.0),
        ("mixed", "adaptive"): (1200.0, 25.0),
    }
    for (workload, mode), (med, iqr) in values.items():
        write_result(root, workload, mode, median=med, iqr=iqr)


class CompareResultsTests(unittest.TestCase):
    def test_complete_matrix_and_noise_floor(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "results"
            root.mkdir()
            write_complete_matrix(root)
            report = compare.build_report([str(root)])
            self.assertEqual(report["verdict"], "COMPLETE", report)
            self.assertEqual(report["errors"], [])
            self.assertEqual(report["missing"], [])
            self.assertEqual(len(report["included"]), 9)
            rows = {(r["workload"], r["metric"]): r for r in report["comparisons"]}
            lat = rows[("latency", "p99_us")]
            self.assertEqual(lat["direction"], "lower")
            self.assertEqual(lat["modes"]["a"]["median"], 100.0)
            self.assertEqual(lat["noise_floor"]["iqr"], 5.0)
            self.assertEqual(lat["comparisons"]["b"]["delta"], -20.0)
            self.assertEqual(lat["comparisons"]["b"]["pct"], -20.0)
            self.assertTrue(lat["comparisons"]["b"]["better_than_a"])
            self.assertTrue(lat["comparisons"]["b"]["beyond_baseline_iqr"])
            self.assertEqual(lat["comparisons"]["adaptive"]["pct"], -30.0)
            self.assertTrue(lat["comparisons"]["adaptive"]["beyond_baseline_iqr"])
            tput = rows[("throughput", "duration_s")]
            self.assertFalse(tput["comparisons"]["b"]["better_than_a"])
            self.assertTrue(tput["comparisons"]["adaptive"]["better_than_a"])
            mixed = rows[("mixed", "throughput_eps")]
            self.assertEqual(mixed["direction"], "higher")
            self.assertFalse(mixed["comparisons"]["b"]["better_than_a"])
            self.assertTrue(mixed["comparisons"]["adaptive"]["better_than_a"])
            with contextlib.redirect_stdout(io.StringIO()):
                rc = compare.main([str(root), "--json"])
            self.assertEqual(rc, 0)

    def test_cli_out_files(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "results"
            root.mkdir()
            write_complete_matrix(root)
            out = Path(td) / "out"
            with contextlib.redirect_stdout(io.StringIO()):
                rc = compare.main([str(root), "--out", str(out)])
            self.assertEqual(rc, 0)
            report = json.loads((out / "comparison.json").read_text(encoding="utf-8"))
            self.assertEqual(report["verdict"], "COMPLETE")
            md = (out / "comparison.md").read_text(encoding="utf-8")
            self.assertIn("verdict: **COMPLETE**", md)
            self.assertIn("latency", md)
            csv_lines = (out / "comparison.csv").read_text(encoding="utf-8").splitlines()
            self.assertEqual(csv_lines[0].split(",")[0], "workload")
            self.assertEqual(len(csv_lines), 1 + 9)

    def test_excludes_appendix_skeleton_incomplete_and_unreportable_adaptive(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "results"
            root.mkdir()
            write_result(root, "latency", "a")
            write_result(root, "latency", "b",
                         fp=make_fingerprint("b", profile="l2-bare"), appendix=True)
            write_result(root, "throughput", "a", measured=False, status="placeholder")
            write_result(root, "mixed", "a", reps_found=4)
            write_result(root, "mixed", "b", fixed_vars={"applied": False})
            write_result(root, "latency", "adaptive", reportable=False)
            report = compare.build_report([str(root)])
            self.assertEqual(report["verdict"], "PARTIAL", report)
            reasons = {Path(x["path"]).name: " ".join(x["reasons"]) for x in report["excluded"]}
            self.assertEqual(len(report["excluded"]), 5)
            joined = "\n".join(reasons.values())
            self.assertIn("appendix", joined)
            self.assertIn("not a measured result", joined)
            self.assertIn("reps expected/found", joined)
            self.assertIn("fixed_vars.applied", joined)
            self.assertIn("adaptive reportable", joined)
            self.assertEqual(len(report["included"]), 1)
            with contextlib.redirect_stdout(io.StringIO()):
                rc = compare.main([str(root)])
            self.assertEqual(rc, 1)

    def test_duplicate_cell_invalidates(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "results"
            root.mkdir()
            write_complete_matrix(root)
            write_result(root, "latency", "a", suffix="-dup")
            report = compare.build_report([str(root)])
            self.assertEqual(report["verdict"], "INVALID")
            self.assertTrue(any("duplicate result for latency/a" in e for e in report["errors"]))
            with contextlib.redirect_stdout(io.StringIO()):
                rc = compare.main([str(root), "--json"])
            self.assertEqual(rc, 2)

    def test_environment_drift_invalidates(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "results"
            root.mkdir()
            write_complete_matrix(root)
            target = root / "20261220-000000-l2-bare-latency-b-scx_rusty"
            fp = make_fingerprint("b", cpuset="0-7")
            (target / "env-fingerprint.json").write_text(json.dumps(fp), encoding="utf-8")
            report = compare.build_report([str(root)])
            self.assertEqual(report["verdict"], "INVALID")
            self.assertTrue(any("cpuset differs" in e for e in report["errors"]), report)
            self.assertFalse(any("kernel_cmdline differs" in e for e in report["errors"]))

    def test_mixed_placement_drift_invalidates(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "results"
            root.mkdir()
            write_complete_matrix(root)
            target = root / "20261220-000000-l2-bare-mixed-b-scx_rusty"
            fp = make_fingerprint("b", mixed_placement={
                "sysbench_cpus": "0-15",
                "redis_server_cpus": "0-15",
                "redis_client_cpus": "0-15",
            })
            (target / "env-fingerprint.json").write_text(json.dumps(fp), encoding="utf-8")
            report = compare.build_report([str(root)])
            self.assertEqual(report["verdict"], "INVALID")
            self.assertTrue(any("mixed_placement differs" in e
                                for e in report["errors"]), report)

    def test_governor_not_performance_invalidates(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "results"
            root.mkdir()
            write_result(root, "latency", "a")
            path = write_result(root, "latency", "b",
                                fp=make_fingerprint("b", cpu_governor="powersave"))
            report = compare.build_report([str(root)])
            self.assertEqual(report["verdict"], "INVALID")
            self.assertTrue(any("governor='powersave'" in e for e in report["errors"]), report)

    def test_no_data(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "empty"
            root.mkdir()
            report = compare.build_report([str(root)])
            self.assertEqual(report["verdict"], "NO_DATA")
            self.assertEqual(report["errors"], [])
            self.assertTrue(any("no result directories" in w for w in report["warnings"]))
            with contextlib.redirect_stdout(io.StringIO()):
                rc = compare.main([str(root), "--json"])
            self.assertEqual(rc, 2)


if __name__ == "__main__":
    unittest.main()
