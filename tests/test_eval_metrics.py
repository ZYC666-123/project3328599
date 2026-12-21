import contextlib
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
import types
from typing import Any
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]


def load_module(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load module: {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


latency = load_module("ace_run_latency", ROOT / "eval" / "workloads" / "run_latency.py")
emit = load_module("ace_eval_emit", ROOT / "eval" / "workloads" / "_emit.py")
summarize = load_module("ace_eval_summarize", ROOT / "eval" / "summarize.py")
mixed = load_module("ace_run_mixed", ROOT / "eval" / "workloads" / "run_mixed.py")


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



class EvalFingerprintTests(unittest.TestCase):
    def test_scx_version_reads_scx_bin_dir(self):
        with tempfile.TemporaryDirectory() as td:
            exe = Path(td) / "scx_rusty"
            exe.write_text("#!/bin/sh\necho 'scx_rusty 1.0.10'\n", encoding="utf-8")
            exe.chmod(0o755)
            with mock.patch.dict(os.environ, {"SCX_BIN_DIR": td, "PATH": ""}, clear=True):
                self.assertEqual(summarize.scx_version("scx_rusty"), "scx_rusty 1.0.10")
                info = summarize.scx_binary_info("scx_rusty")
            self.assertEqual(info["path"], str(exe))
            self.assertEqual(len(info["sha256"]), len("sha256:") + 64)

    def test_scx_version_records_binary_when_version_flag_fails(self):
        with tempfile.TemporaryDirectory() as td:
            exe = Path(td) / "scx_rusty"
            exe.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
            exe.chmod(0o755)
            with mock.patch.dict(os.environ, {"SCX_BIN_DIR": td, "PATH": ""}, clear=True):
                version = summarize.scx_version("scx_rusty")
            self.assertTrue(version.startswith("present ("), version)
            self.assertIn(str(exe), version)

    def test_wrk2_version_hashes_real_binary_not_path_wrapper(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            wrap = root / "wrap"
            real = root / "real"
            wrap.mkdir()
            real.mkdir()
            marker = root / "wrapper-ran"
            wrapper = wrap / "wrk2"
            wrapper.write_text(
                "#!/bin/sh\ntouch %s\necho 'wrk 9.9 [epoll] wrapper'\n" % marker,
                encoding="utf-8")
            wrapper.chmod(0o755)
            real_bin = real / "wrk2"
            real_bin.write_bytes(Path("/bin/true").read_bytes())
            real_bin.chmod(0o755)
            expected = "sha256:" + hashlib.sha256(real_bin.read_bytes()).hexdigest()[:12]
            with mock.patch.dict(
                    os.environ, {"PATH": "%s:%s" % (wrap, real)}, clear=True):
                value = summarize.wrk2_version()
            self.assertEqual(value, expected)
            self.assertFalse(marker.exists())

    def test_nginx_config_prefers_running_master_private_config(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            conf = root / "private-nginx.conf"
            conf.write_text("worker_processes 1;\n", encoding="utf-8")
            nginx = bin_dir / "nginx"
            nginx.write_text(
                "#!/bin/sh\n"
                "case \" $* \" in\n"
                "  *\" -c %s \"*) printf 'worker_processes 1;\\nserver { listen 127.0.0.1:80; }\\n' ;;\n"
                "  *) printf 'worker_processes auto;\\n' ;;\n"
                "esac\n" % conf, encoding="utf-8")
            nginx.chmod(0o755)
            proc = root / "proc"
            pid_dir = proc / "5818"
            pid_dir.mkdir(parents=True)
            (pid_dir / "comm").write_text("nginx\n", encoding="utf-8")
            (pid_dir / "cmdline").write_bytes(
                ("nginx: master process /usr/sbin/nginx -c %s\0" % conf).encode("utf-8"))
            with mock.patch.dict(os.environ, {"PATH": str(bin_dir)}, clear=True):
                info = summarize.nginx_config(proc_root=str(proc))
            self.assertEqual(info["worker_processes"], "1")
            self.assertEqual(info["config_path"], str(conf))
            self.assertEqual(
                info["config_sha256"],
                hashlib.sha256(
                    "worker_processes 1;\nserver { listen 127.0.0.1:80; }".encode("utf-8")
                ).hexdigest())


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

    def test_judge_round_accepts_planned_stop_with_null_requested(self):
        item = summarize._round_item_from_doc(
            "run-rep-1-latency", _agent_summary(windows=70, requested=None))
        self.assertEqual(summarize.judge_round(item), [])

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

class EvalMixedSplitTests(unittest.TestCase):
    def _write_smt(self, root, cpus=range(16)):
        for cpu in cpus:
            base = cpu - (cpu % 2)
            path = Path(root) / ("cpu%d" % cpu) / "topology" / "thread_siblings_list"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("%d-%d\n" % (base, base + 1), encoding="utf-8")

    def test_parse_and_format_cpu_list(self):
        self.assertEqual(mixed.parse_cpu_list("0-3,5,7-8"), [0, 1, 2, 3, 5, 7, 8])
        self.assertEqual(mixed.format_cpu_list([0, 1, 2, 3, 5, 7, 8]), "0-3,5,7-8")
        for bad in ("", "0-", "3-1", "x", "0,,1"):
            with self.assertRaises(ValueError):
                mixed.parse_cpu_list(bad)

    def test_validate_split_accepts_disjoint_non_smt_groups(self):
        with tempfile.TemporaryDirectory() as td:
            self._write_smt(td)
            placement = mixed.validate_split("0-15", "0-7", "8-15", sysfs_cpu_root=td)
        self.assertEqual(placement, {
            "sysbench_cpus": "0-15",
            "redis_server_cpus": "0-7",
            "redis_client_cpus": "8-15",
        })

    def test_validate_split_rejects_bad_layouts(self):
        with tempfile.TemporaryDirectory() as td:
            self._write_smt(td)
            with self.assertRaisesRegex(ValueError, "overlap"):
                mixed.validate_split("0-15", "0-8", "8-15", sysfs_cpu_root=td)
            with self.assertRaisesRegex(ValueError, "share physical core"):
                mixed.validate_split("0-15", "0-6", "7-15", sysfs_cpu_root=td)
            with self.assertRaisesRegex(ValueError, "not within"):
                mixed.validate_split("0-14", "0-7", "8-15", sysfs_cpu_root=td)
            with self.assertRaisesRegex(ValueError, "cannot read SMT topology"):
                mixed.validate_split("0-15", "0-7", "8-15",
                                     sysfs_cpu_root=Path(td) / "missing")

    def test_redis_server_affinity_checks_all_threads(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "proc" / "123"
            for tid, allowed in (("123", "0-7"), ("124", "0-7")):
                task = root / "task" / tid
                task.mkdir(parents=True)
                (task / "status").write_text(
                    "Name:\tredis-server\nCpus_allowed_list:\t%s\n" % allowed,
                    encoding="utf-8")
            self.assertEqual(mixed.thread_allowed_lists(123, proc_root=Path(td) / "proc"),
                             {"123": "0-7", "124": "0-7"})
            with mock.patch.object(mixed, "redis_info_server",
                                   return_value="redis_version:7.0\nprocess_id:123\n"):
                pid, actual = mixed.redis_server_affinity(
                    "127.0.0.1", 6379, "0-7", proc_root=Path(td) / "proc")
                self.assertEqual(pid, 123)
                self.assertEqual(set(actual.values()), {"0-7"})
                with self.assertRaisesRegex(ValueError, "affinity mismatch"):
                    mixed.redis_server_affinity(
                        "127.0.0.1", 6379, "8-15", proc_root=Path(td) / "proc")

    def test_emit_and_fingerprint_record_placement(self):
        args = types.SimpleNamespace(
            workload="mixed", rep=1, profile="l2-bare", baseline="a",
            mode="skeleton", duration=60, warmup=10, cpuset="0-15",
            server_cpus="0-7", client_cpus="8-15",
        )
        payload = emit.skeleton_payload(args, "see run_mixed.py")
        self.assertEqual(payload["mixed_placement"], {
            "sysbench_cpus": "0-15",
            "redis_server_cpus": "0-7",
            "redis_client_cpus": "8-15",
        })
        args.server_cpus = args.client_cpus = ""
        self.assertNotIn("mixed_placement", emit.skeleton_payload(args, "see run_mixed.py"))
        self.assertEqual(
            summarize.mixed_placement_doc("0-15", "0-07", "8-15"),
            {"sysbench_cpus": "0-15", "redis_server_cpus": "0-7",
             "redis_client_cpus": "8-15"})
        self.assertIsNone(summarize.mixed_placement_doc("0-15", "", ""))


if __name__ == "__main__":
    unittest.main()
