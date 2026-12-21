import contextlib
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
from typing import Any
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]


def load_module(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load module: {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


audit = load_module("ace_eval_audit_mixed_diag", ROOT / "eval" / "audit_mixed_diag.py")


def fingerprint(scripts: dict[str, str] | None = None) -> dict[str, Any]:
    return {
        "boot": "boot-1234",
        "source_base": "9b9cf5fde78c39b78ed1694b2ca75fc7e09e8b08",
        "kernel": "6.12.119-200.oe2403sp3.x86_64",
        "binaries": {name: ["/usr/bin/" + name, "a" * 64]
                     for name in audit.BIN_NAMES},
        "governors": {"cpu%d" % i: "performance" for i in range(32)},
        "no_turbo": "1",
        "scripts": scripts or {name: "b" * 64 for name in audit.SCRIPT_NAMES},
        "thp": "[madvise] always [never]",
        "services": "active\nactive\nactive\n",
    }


def jsonl(rows: list[dict[str, Any]]) -> str:
    return "".join(json.dumps(row) + "\n" for row in rows)


def base_files(fp: dict[str, Any]) -> dict[str, Any]:
    files: dict[str, Any] = {
        "series.json": {"formal": False, "status": "DIAGNOSTIC_ONLY", "completed": ["A", "B"]}
    }
    for label, is_b in (("A", False), ("B", True)):
        prefix = label + "/"
        server_pid = 100 if label == "A" else 101
        client_pid = 200 if label == "A" else 201
        files[prefix + "before.json"] = fp
        files[prefix + "after.json"] = fp
        files[prefix + "result.json"] = {"formal": False, "errors": []}
        files[prefix + "kernel.log"] = "kernel log line\n"
        files[prefix + "client.log"] = (
            "SET: 1000.0 requests per second, p50=0.5 msec\n"
            "GET: 900.0 requests per second, p50=0.6 msec\n")
        files[prefix + "client.jsonl"] = jsonl([{"received_ns": 1, "text": "SET/GET"}])
        state_rows = [
            {"ts_ns": 1, "name": "server", "pid": server_pid, "argv": ["redis-server"]},
            {"ts_ns": 2, "name": "client", "pid": client_pid, "argv": ["redis-benchmark"]},
        ]
        if is_b:
            state_rows += [
                {"ts_ns": 3, "state": ["disabled", ""], "rc": {}},
                {"ts_ns": 4, "state": ["enabled", "rusty"], "rc": {}},
            ]
            files[prefix + "scheduler.log"] = "Rusty scheduler started!\n"
            files[prefix + "rusty.log"] = "100 mig=0 task_err=0\n"
            files[prefix + "rusty.jsonl"] = jsonl([{"received_ns": 1, "text": "mig=0"}])
        else:
            state_rows.append({"ts_ns": 3, "state": ["disabled", ""], "rc": {}})
        state_rows.append({"ts_ns": 9, "cleanup": {"client": 0, "server": 0}, "errors": []})
        files[prefix + "state.jsonl"] = jsonl(state_rows)
        pair_state, pair_ops = ("enabled", "rusty") if is_b else ("disabled", None)
        sample_rows = [
            {"formal": False, "baseline": label.lower(), "start_ns": 1},
            {"ts_ns": 10, "state": pair_state, "ops": pair_ops,
             "threads": [{"pid": server_pid, "allowed": "0-15"},
                         {"pid": client_pid, "allowed": "0-9,12-15"}]},
            {"end_ns": 20, "attempted": False, "final_state": "disabled"},
        ]
        files[prefix + "samples/window.jsonl"] = jsonl(sample_rows)
    return files


def write_bundle(root: str | Path, files: dict[str, Any], zipped: bool = False) -> Path:
    root_path = Path(root)
    for name, content in files.items():
        path = root_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, (dict, list)):
            path.write_text(json.dumps(content, indent=2) + "\n", encoding="utf-8")
        else:
            path.write_text(str(content), encoding="utf-8")
    if not zipped:
        return root_path
    zpath = root_path.with_suffix(".zip")
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as zf:
        for path in sorted(root_path.rglob("*")):
            if path.is_file():
                zf.write(path, path.relative_to(root_path).as_posix())
    return zpath


class MixedDiagnosticAuditTests(unittest.TestCase):
    def test_split_masks(self):
        plan = dict(server="0", client="2", siblings={"0": "0-1", "2": "2-3"})
        errors = []
        self.assertEqual(audit._masks(dict(placement=plan), errors), ("0", "2"))
        self.assertFalse(errors)
        plan["siblings"]["2"] = "0-3"
        audit._masks(dict(placement=plan), errors)
        self.assertTrue(errors)

    def test_good_bundle_dir_and_zip(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "ace-mixed-test"
            fp = fingerprint()
            files = base_files(fp)
            write_bundle(root, files)
            for path in (root, write_bundle(Path(td) / "zip-src", files, zipped=True)):
                report = audit.audit_package(path)
                self.assertEqual(report["verdict"], "DIAGNOSTIC_ONLY")
                self.assertEqual(report["errors"], [], report)
                self.assertEqual(report["warnings"], [], report)
                self.assertEqual(report["labels"]["A"]["seen"], ["client", "server"])
                self.assertEqual(report["labels"]["B"]["bad_policy_samples"], 0)

    def test_blocked_stall_bundle_is_consistent(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "bundle"
            fp = fingerprint()
            files = base_files(fp)
            files["series.json"] = {
                "formal": False, "status": "BLOCKED", "completed": ["A"],
                "error": "RuntimeError('kernel stall: ...')",
            }
            p = "B/"
            files[p + "result.json"] = {
                "formal": False, "errors": ["RuntimeError('kernel stall: runnable task stall')"]}
            files[p + "kernel.log"] = "runnable task stall (kworker/11:1H failed to run for 12.783s)\n"
            files[p + "scheduler.log"] = "runnable task stall\n"
            files[p + "state.jsonl"] = jsonl([
                {"ts_ns": 1, "name": "server", "pid": 101, "argv": ["redis-server"]},
                {"ts_ns": 2, "name": "client", "pid": 201, "argv": ["redis-benchmark"]},
                {"ts_ns": 3, "state": ["enabled", "rusty"], "rc": {}},
                {"ts_ns": 4, "state": ["disabled", ""], "rc": {}},
                {"ts_ns": 9, "cleanup": {"client": 0, "server": 0},
                 "errors": ["RuntimeError('kernel stall')"]},
            ])
            write_bundle(root, files)
            report = audit.audit_package(root)
            self.assertEqual(report["verdict"], "BLOCKED", report)
            self.assertEqual(report["errors"], [], report)
            self.assertTrue(report["labels"].get("B", {}).get("stall_marker"))
            with contextlib.redirect_stdout(io.StringIO()):
                rc = audit.main([str(root)])
            self.assertEqual(rc, 1)

    def test_wrong_client_mask_invalidates(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "bundle"
            fp = fingerprint()
            files = base_files(fp)
            window = files["A/samples/window.jsonl"].replace('"0-9,12-15"', '"0-15"')
            files["A/samples/window.jsonl"] = window
            write_bundle(root, files)
            report = audit.audit_package(root)
            self.assertEqual(report["verdict"], "INVALID")
            self.assertTrue(any("allowed='0-15'" in e for e in report["errors"]), report)

    def test_fingerprint_drift_and_retry_invalid(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "bundle"
            fp = fingerprint()
            files = base_files(fp)
            files["B/after.json"] = dict(fp, boot="other-boot")
            write_bundle(root, files)
            report = audit.audit_package(root)
            self.assertEqual(report["verdict"], "INVALID")
            joined = "\n".join(report["errors"])
            self.assertIn("before/after fingerprint differs", joined)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "bundle"
            files = base_files(fingerprint())
            files["series.json"]["completed"] = ["A", "A"]
            write_bundle(root, files)
            report = audit.audit_package(root)
            self.assertEqual(report["verdict"], "INVALID")
            self.assertTrue(any("series.completed" in e for e in report["errors"]))

    def test_cleanup_tail_sample_is_warning(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "bundle"
            fp = fingerprint()
            files = base_files(fp)
            files["B/samples/window.jsonl"] = files["B/samples/window.jsonl"].replace(
                '{"end_ns": 20, "attempted": false, "final_state": "disabled"}\n',
                json.dumps({"ts_ns": 15, "state": "disabled", "ops": None, "threads": []}) + "\n")
            write_bundle(root, files)
            report = audit.audit_package(root)
            self.assertEqual(report["verdict"], "DIAGNOSTIC_ONLY", report)
            self.assertEqual(report["errors"], [])
            self.assertTrue(any("cleanup tail" in w for w in report["warnings"]), report)

    def test_code_dir_hash_mismatch_invalidates(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "bundle"
            code = Path(td) / "code"
            code.mkdir()
            scripts = {}
            for name in audit.SCRIPT_NAMES:
                (code / name).write_text("# " + name + "\n", encoding="utf-8")
                scripts[name] = hashlib.sha256((code / name).read_bytes()).hexdigest()
            fp = fingerprint(scripts=scripts)
            files = base_files(fp)
            write_bundle(root, files)
            self.assertEqual(audit.audit_package(root, code_dir=code)["errors"], [])
            (code / "mixed_ab.py").write_text("# changed\n", encoding="utf-8")
            report = audit.audit_package(root, code_dir=code)
            self.assertEqual(report["verdict"], "INVALID")
            self.assertTrue(any("script hash mismatch" in e for e in report["errors"]))

    def test_missing_rusty_stats_invalidates(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "bundle"
            files = base_files(fingerprint())
            files["B/rusty.log"] = "Rusty stats unavailable\n"
            write_bundle(root, files)
            report = audit.audit_package(root)
            self.assertEqual(report["verdict"], "INVALID")
            self.assertTrue(any("missing mig=" in e for e in report["errors"]))

    def test_cli_exit_codes(self):
        with tempfile.TemporaryDirectory() as td:
            good = Path(td) / "good"
            write_bundle(good, base_files(fingerprint()))
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(audit.main([str(good), "--json"]), 0)
            bad = Path(td) / "bad"
            files = base_files(fingerprint())
            files["B/result.json"] = {"formal": True, "errors": []}
            write_bundle(bad, files)
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(audit.main([str(bad)]), 2)


if __name__ == "__main__":
    unittest.main()
