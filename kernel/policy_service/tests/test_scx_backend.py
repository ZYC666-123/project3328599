# SPDX-License-Identifier: Apache-2.0
"""D7 real-backend tests using fake sched_ext sysfs and fake child processes.

These tests never load a real BPF scheduler and do not require root.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scx_backend import ScxBackend


class FakeProcess:
    def __init__(self, state_file: Path, ops_file: Path, policy: str, *, fail=False):
        self.state_file = state_file
        self.ops_file = ops_file
        self.policy = policy
        self.returncode = 1 if fail else None
        if not fail:
            self.state_file.write_text("enabled\n", encoding="utf-8")
            self.ops_file.write_text(policy.removeprefix("scx_") + "\n", encoding="utf-8")

    def poll(self):
        return self.returncode

    def terminate(self):
        self.state_file.write_text("disabled\n", encoding="utf-8")
        self.ops_file.write_text("", encoding="utf-8")
        self.returncode = 0

    def kill(self):
        self.state_file.write_text("disabled\n", encoding="utf-8")
        self.ops_file.write_text("", encoding="utf-8")
        self.returncode = -9

    def wait(self, timeout=None):
        if self.returncode is None:
            self.terminate()
        return self.returncode

    def crash(self):
        self.state_file.write_text("disabled\n", encoding="utf-8")
        self.ops_file.write_text("", encoding="utf-8")
        self.returncode = 137


class FakePopenFactory:
    def __init__(self, state_file: Path, ops_file: Path, fail_policies=()):
        self.state_file = state_file
        self.ops_file = ops_file
        self.fail_policies = set(fail_policies)
        self.processes = []
        self.commands = []

    def __call__(self, command, **kwargs):
        self.commands.append(command)
        policy = Path(command[0]).name
        proc = FakeProcess(
            self.state_file,
            self.ops_file,
            policy,
            fail=policy in self.fail_policies,
        )
        self.processes.append(proc)
        return proc


class ScxBackendTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.bin_dir = root / "bin"
        self.bin_dir.mkdir()
        for name in ("scx_simple", "scx_rusty"):
            path = self.bin_dir / name
            path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            path.chmod(0o755)
        self.sysfs = root / "sched_ext"
        (self.sysfs / "root").mkdir(parents=True)
        self.state_file = self.sysfs / "state"
        self.ops_file = self.sysfs / "root" / "ops"
        self.state_file.write_text("disabled\n", encoding="utf-8")
        self.ops_file.write_text("", encoding="utf-8")
        self.btf = root / "btf" / "vmlinux"
        self.btf.parent.mkdir()
        self.btf.write_text("fake-btf", encoding="utf-8")
        self.factory = FakePopenFactory(self.state_file, self.ops_file)
        self.backend = self.make_backend()

    def test_unsupported_kernel_shutdown_without_sched_ext(self):
        backend = self.make_backend(kernel_release="6.6.0-stock",
                                    sysfs_root=str(self.sysfs / "absent"))
        self.assertEqual(backend.apply("scx_simple")["error"]["code"], "E_NOT_SUPPORTED")
        self.assertEqual(backend.unload()["error"]["code"], "E_BUSY")
        with self.assertLogs("ace.policy_service.scx", level="INFO") as captured:
            backend.close()
        self.assertIn("shutdown_no_sched_ext", captured.output[0])
        self.assertFalse(any(r.levelname == "ERROR" for r in captured.records))
        self.assertEqual(self.factory.processes, [])

    def test_supported_kernel_missing_sysfs_still_reports_shutdown_error(self):
        backend = self.make_backend(sysfs_root=str(self.sysfs / "absent"))
        with self.assertLogs("ace.policy_service.scx", level="ERROR"):
            backend.close()

    def test_delayed_exit_preserves_handle_until_refresh(self):
        from unittest.mock import Mock
        self.assertTrue(self.backend.apply("scx_simple")["ok"])
        proc = self.factory.processes[-1]
        def detach():
            self.state_file.write_text("disabled\n")
            self.ops_file.write_text("")

        proc.terminate = detach
        proc.kill = lambda: None
        proc.wait = Mock(side_effect=subprocess.TimeoutExpired("scheduler", 0))
        self.assertFalse(self.backend.unload().get("ok"))
        self.assertEqual(self.backend.status()["state"], "disabling")
        self.assertIs(self.backend._proc, proc)
        self.assertFalse(self.backend.apply("scx_rusty").get("ok"))
        self.assertEqual(len(self.factory.processes), 1)
        proc.returncode = -9
        self.backend.status()
        self.assertIsNone(self.backend._proc)
        self.assertTrue(self.backend.unload()["ok"])

    def test_lavd_synchronous_term_passes_real_log_verifier(self):
        from verify_lavd_stop import verify
        (self.bin_dir / "scx_lavd").touch(mode=0o755)
        self.backend.close()
        self.backend = self.make_backend(stop_timeout=None)
        launch = self.backend._popen

        def with_pid(*args, **kwargs):
            proc = launch(*args, **kwargs)
            proc.pid = 2093
            return proc

        self.backend._popen = with_pid
        with self.assertLogs("ace.policy_service.scx", level="INFO") as logs:
            self.assertTrue(self.backend.apply("scx_lavd")["ok"])
            self.assertTrue(self.backend.unload()["ok"])
        events = [json.loads(line.split("scx_event ", 1)[1])
                  for line in logs.output if "scx_event " in line]
        self.assertTrue(verify(events, os.getpid())["graceful"])

    def test_lavd_unload_waits_for_delayed_reap_six_times(self):
        # Model the R5 ordering: sysfs detaches first, waitpid succeeds
        # only after the old 500 ms deadline. No workload retries.
        from unittest.mock import patch
        (self.bin_dir / "scx_lavd").touch(mode=0o755)
        self.backend.close()
        self.backend = self.make_backend(stop_timeout=None)
        for delay in (0.65, 1.01, 1.214, 1.265, 1.45, 1.59):
            self.assertTrue(self.backend.apply("scx_lavd")["ok"])
            proc = self.backend._proc
            clock = [0.0]
            def detach():
                self.state_file.write_text("disabled")
                self.ops_file.write_text("")
            def wait(timeout):
                clock[0] += min(timeout, delay - clock[0])
                if clock[0] < delay:
                    raise subprocess.TimeoutExpired("scx_lavd", timeout)
                proc.returncode = 0
                return 0
            with patch("scx_backend.time.monotonic", side_effect=lambda: clock[0]), \
                    patch.object(proc, "terminate", detach), patch.object(proc, "wait", wait), \
                    patch.object(proc, "kill") as kill:
                result = self.backend.unload()
            self.assertTrue(result["ok"], result)
            kill.assert_not_called()
            self.assertEqual(proc.returncode, 0)
            self.assertIsNone(self.backend._proc)

    def test_lavd_reap_deadline_is_bounded_and_retains_ownership(self):
        from unittest.mock import patch
        (self.bin_dir / "scx_lavd").touch(mode=0o755)
        self.backend.close()
        self.backend = self.make_backend(stop_timeout=None)
        self.assertTrue(self.backend.apply("scx_lavd")["ok"])
        proc = self.backend._proc
        clock = [0.0]
        def detach():
            self.state_file.write_text("disabled")
            self.ops_file.write_text("")
        def wait(timeout):
            clock[0] += timeout
            raise subprocess.TimeoutExpired("scx_lavd", timeout)
        with patch("scx_backend.time.monotonic", side_effect=lambda: clock[0]), \
                patch.object(proc, "terminate", detach), patch.object(proc, "wait", wait), \
                patch.object(proc, "kill", side_effect=lambda: self.assertAlmostEqual(clock[0], 1.6)) as kill:
            self.assertEqual(self.backend.unload()["error"]["code"], "E_BUSY")
        kill.assert_called_once()
        self.assertAlmostEqual(clock[0], 2.0)
        self.assertIs(self.backend._proc, proc)
        self.assertEqual(self.backend.apply("scx_simple")["error"]["code"], "E_BUSY")
        proc.returncode = -9
        self.assertEqual(self.backend.status()["state"], "disabled")
        self.assertIsNone(self.backend._proc)

    def test_lavd_exit_at_term_boundary_is_reaped_without_kill(self):
        from unittest.mock import patch
        (self.bin_dir / "scx_lavd").touch(mode=0o755)
        self.assertTrue(self.backend.apply("scx_lavd")["ok"])
        proc = self.backend._proc
        def wait(timeout):
            self.assertLessEqual(timeout, 0.025 + 1e-9)  # explicit 50 ms override
            proc.returncode = 0
            raise subprocess.TimeoutExpired("scx_lavd", timeout)
        def detach():
            self.state_file.write_text("disabled")
            self.ops_file.write_text("")
        with patch.object(proc, "terminate", detach), patch.object(proc, "wait", wait), \
                patch.object(proc, "kill") as kill:
            self.assertTrue(self.backend.unload()["ok"])
        kill.assert_not_called()
        self.assertIsNone(self.backend._proc)

    def test_repeated_real_child_reaping(self):
        def launch(command, **kwargs):
            self.state_file.write_text("enabled\n")
            self.ops_file.write_text("simple\n")
            proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(10)"], **kwargs)
            stop = proc.terminate

            def detach():
                self.state_file.write_text("disabled\n")
                self.ops_file.write_text("")
                stop()

            proc.terminate = detach
            return proc

        backend = self.make_backend(popen_factory=launch, stop_timeout=1)
        self.backend.close()
        self.backend = backend
        for _ in range(6):
            self.assertTrue(backend.apply("scx_simple")["ok"])
            proc = backend._proc
            self.assertTrue(backend.unload()["ok"])
            self.assertIsNotNone(proc.returncode)
            if sys.platform.startswith("linux"):
                with self.assertRaises(ChildProcessError):
                    os.waitpid(proc.pid, os.WNOHANG)

    def make_backend(self, **kwargs):
        options = {
            "bin_dir": str(self.bin_dir),
            "sysfs_root": str(self.sysfs),
            "btf_path": str(self.btf),
            "expected_kernel": "6.12.119",
            "kernel_release": "6.12.119-test",
            "log_dir": str(Path(self.tmp.name) / "logs"),
            "startup_timeout": 0.05,
            "stop_timeout": 0.05,
            "poll_interval": 0.001,
            "popen_factory": self.factory,
            "require_root": False,
            "start_monitor": False,
        }
        options.update(kwargs)
        return ScxBackend(**options)

    def tearDown(self):
        self.backend.close()
        self.tmp.cleanup()

    def test_policy_catalog_only_advertises_installed_d7_binaries(self):
        self.assertEqual([p["name"] for p in self.backend.policies()], ["scx_simple", "scx_rusty"])
        (self.bin_dir / "scx_rusty").unlink()
        self.assertEqual([p["name"] for p in self.backend.policies()], ["scx_simple"])

    def test_ace_parameterized_switch_and_rollback(self):
        ace = self.bin_dir / "scx_ace"
        self.backend.enable_ace = True
        self.assertEqual(self.backend.apply("scx_ace")["error"]["code"], "E_LOAD_FAIL")
        ace.touch(mode=0o755)
        schema = self.backend.policies()[-1]["params_schema"]
        self.assertEqual(schema["properties"]["slice_us"]["default"], 4000)
        for invalid in ({"slice_us": True}, {"slice_us": 499}, {"preempt_us": 4001},
                        {"affinity": "socket"}, {"unknown": 1}):
            self.assertEqual(self.backend.apply("scx_ace", invalid)["error"]["code"], "E_PARAM")
        self.assertTrue(self.backend.apply("scx_simple")["ok"])
        params = {"slice_us": 8000, "affinity": "llc"}
        self.assertTrue(self.backend.apply("scx_ace", params)["ok"])
        argv = self.factory.commands[-1]
        self.assertEqual(argv[1:], ["--slice-us", "8000", "--preempt-us", "0", "--affinity", "llc"])
        self.assertEqual(self.backend.apply("scx_ace", dict(params, preempt_us=0))["switch_ms"], 0)
        self.assertEqual(len(self.factory.commands), 2)
        self.factory.fail_policies.add("scx_rusty")
        self.assertEqual(self.backend.apply("scx_rusty")["error"]["code"], "E_LOAD_FAIL")
        self.assertEqual(self.factory.commands[-1], argv)
        self.factory.fail_policies.clear()
        for policy in ("scx_rusty", "scx_ace", "scx_simple"):
            self.assertTrue(self.backend.apply(policy)["ok"])
        self.assertTrue(self.backend.unload()["ok"])
        self.assertTrue(all(p.poll() == 0 for p in self.factory.processes if p.policy != "scx_rusty"))

    def test_apply_idempotency_status_and_unload(self):
        first = self.backend.apply("scx_simple", {})
        self.assertTrue(first["ok"], first)
        self.assertEqual(first["ops"], "scx_simple")
        self.assertEqual(self.backend.apply("scx_simple", {})["switch_ms"], 0)
        self.assertEqual(self.backend.status()["state"], "enabled")
        self.assertEqual(self.backend.unload(), {"ok": True, "state": "disabled"})
        self.assertEqual(self.backend.status()["state"], "disabled")

    def test_extended_policy_preflight_switch_and_watchdog(self):
        self.assertTrue(self.backend.apply("scx_simple")["ok"])
        first = self.factory.processes[-1]
        for name in ("scx_lavd", "scx_bpfland"):
            binary = self.bin_dir / name
            binary.touch(mode=0o644)
            # Windows ignores the POSIX executable bit. Emulate X_OK only
            # for this fixture; Linux still checks the actual mode.
            if os.name == "nt":
                from unittest.mock import patch
                access = os.access
                denied = patch("scx_backend.os.access", side_effect=lambda path, mode:
                               False if mode == os.X_OK and Path(path) == binary
                               else access(path, mode))
                denied.start()
                self.addCleanup(denied.stop)
            self.assertNotIn(name, [p["name"] for p in self.backend.policies()])
            self.assertEqual(self.backend.apply(name)["error"]["code"], "E_LOAD_FAIL")
            self.assertEqual(self.backend.apply(name, {"x": 1})["error"]["code"], "E_PARAM")
            if os.name == "nt":
                denied.stop()
            binary.chmod(0o755)
        self.assertIsNone(first.poll())
        for name in ("scx_lavd", "scx_bpfland", "scx_rusty"):
            self.assertIn(name, [p["name"] for p in self.backend.policies()])
            self.assertTrue(self.backend.apply(name)["ok"])
            self.assertEqual(self.backend.status()["ops"], name)
            self.assertEqual(self.backend.apply(name)["switch_ms"], 0)
        self.assertTrue(self.backend.unload()["ok"])
        self.assertTrue(self.backend.apply("scx_lavd")["ok"])
        self.factory.fail_policies.add("scx_bpfland")
        self.assertEqual(self.backend.apply("scx_bpfland")["error"]["code"], "E_LOAD_FAIL")
        self.assertEqual(self.backend.status()["ops"], "scx_lavd")
        self.factory.processes[-1].crash()
        self.assertTrue(self.backend.status()["fallback"])

    def test_hot_switch_between_simple_and_rusty(self):
        self.assertTrue(self.backend.apply("scx_simple", {})["ok"])
        first_proc = self.factory.processes[-1]
        result = self.backend.apply("scx_rusty", {})
        self.assertTrue(result["ok"], result)
        self.assertEqual(first_proc.poll(), 0)
        self.assertEqual(self.backend.status()["ops"], "scx_rusty")

    def test_failed_switch_rolls_back_previous_scheduler(self):
        self.assertTrue(self.backend.apply("scx_simple", {})["ok"])
        self.factory.fail_policies.add("scx_rusty")
        result = self.backend.apply("scx_rusty", {})
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["code"], "E_LOAD_FAIL")
        self.assertIn("scx_simple restored", result["error"]["message"])
        self.assertEqual(self.backend.status()["state"], "enabled")
        self.assertEqual(self.backend.status()["ops"], "scx_simple")

    def test_watchdog_fallback_is_detected_and_reported(self):
        self.assertTrue(self.backend.apply("scx_simple", {})["ok"])
        proc = self.factory.processes[-1]
        proc.crash()
        status = self.backend.status()
        self.assertTrue(status["fallback"])
        self.assertEqual(status["state"], "disabled")
        self.assertIsNone(status["ops"])

    def test_unload_preserves_observed_fallback(self):
        self.assertTrue(self.backend.apply("scx_simple", {})["ok"])
        self.factory.processes[-1].crash()
        with self.assertLogs("ace.policy_service.scx", level="INFO") as logs:
            self.assertEqual(self.backend.unload(), {"ok": True, "state": "disabled"})
        self.assertTrue(self.backend.status()["fallback"])
        self.assertTrue(any("fallback_observed" in entry for entry in logs.output))
        self.assertTrue(any("unload_confirmed" in entry for entry in logs.output))

    def test_unload_checks_kernel_when_no_process_is_owned(self):
        for state, ops in (("enabled", "rusty"), ("disabled", "rusty"), ("unknown", "")):
            with self.subTest(state=state, ops=ops):
                self.state_file.write_text(state)
                self.ops_file.write_text(ops)
                self.assertEqual(self.backend.unload()["error"]["code"], "E_BUSY")
                self.assertEqual(self.state_file.read_text(), state)
        self.state_file.write_text("disabled")
        self.ops_file.write_text("")
        self.assertTrue(self.backend.unload()["ok"])

    def test_unsupported_kernel_and_missing_btf_are_structured(self):
        wrong_kernel = self.make_backend(kernel_release="7.0.0")
        try:
            result = wrong_kernel.apply("scx_simple", {})
            self.assertEqual(result["error"]["code"], "E_NOT_SUPPORTED")
        finally:
            wrong_kernel.close()
        self.btf.unlink()
        result = self.backend.apply("scx_simple", {})
        self.assertEqual(result["error"]["code"], "E_NOT_SUPPORTED")

    def test_non_empty_params_and_unknown_policy_are_rejected(self):
        self.assertEqual(self.backend.apply("scx_simple", {"arbitrary": "value"})["error"]["code"], "E_PARAM")
        self.assertEqual(self.backend.apply("scx_unknown", {})["error"]["code"], "E_PARAM")

    def test_lifecycle_evidence(self):
        with self.assertLogs("ace.policy_service.scx", level="INFO") as logs:
            self.backend.apply("scx_simple")
            self.backend.apply("scx_rusty")
            self.backend.unload()
            self.backend.apply("scx_simple")
            self.factory.fail_policies.add("scx_rusty")
            self.backend.apply("scx_rusty")
            self.factory.processes[-1].crash()
            self.assertTrue(self.backend.status()["fallback"])
            self.backend.apply("scx_simple")
            self.backend.close()
        events = [json.loads(r.getMessage()[10:]) for r in logs.records
                  if r.getMessage().startswith("scx_event ")]
        self.assertEqual([e["reason"] for e in events if e["event"] == "stop_requested"],
                         ["switch", "unload", "switch", "shutdown"])
        self.assertTrue(next(e for e in events if e["event"] == "rollback_result")["restored"])
        fallback = [e for e in events if e["event"] == "fallback_observed"]
        self.assertEqual(len(fallback), 1)
        self.assertEqual(fallback[0]["observation"], "child_exited")
        self.assertEqual(fallback[0]["exit_code"], 137)

    def test_live_child_kernel_detach_is_distinct(self):
        self.backend.apply("scx_simple")
        self.state_file.write_text("disabled")
        with self.assertLogs("ace.policy_service.scx", level="INFO") as logs:
            self.assertTrue(self.backend.status()["fallback"])
        self.assertIn('"observation": "kernel_disabled"', " ".join(logs.output))

    @unittest.skipUnless(sys.platform == "linux", "requires procfs")
    def test_cpu_sampler_reads_live_threads_and_protects_evidence(self):
        script = Path(__file__).resolve().parents[1] / "cpu_placement.py"
        out = Path(self.tmp.name) / "sample.jsonl"
        cmd = [sys.executable, str(script), "--pid", str(os.getpid()), "--seconds", "0.02",
               "--output", str(out)]
        subprocess.run(cmd, check=True)
        records = [json.loads(line) for line in out.read_text().splitlines()]
        self.assertEqual(records[0]["kind"], "host")
        row = next(r for r in records[1]["threads"] if r["tid"] == os.getpid())
        self.assertGreaterEqual(row["last_cpu"], 0)
        self.assertTrue(row["allowed"])
        self.assertEqual(records[-1]["never_sampled"], [])
        self.assertNotEqual(subprocess.run(cmd, capture_output=True).returncode, 0)

    def test_process_termination_shares_one_deadline_for_term_and_kill(self):
        import subprocess

        class StubbornProcess:
            def __init__(self):
                self.killed = False
                self.wait_timeouts = []

            def poll(self):
                return -9 if self.killed else None

            def terminate(self):
                pass

            def kill(self):
                self.killed = True

            def wait(self, timeout=None):
                self.wait_timeouts.append(timeout)
                if not self.killed:
                    raise subprocess.TimeoutExpired("scx_simple", timeout)
                return -9

        proc = StubbornProcess()
        budget = 0.05
        self.backend._terminate_process(proc, timeout=budget)
        self.assertTrue(proc.killed)
        self.assertEqual(len(proc.wait_timeouts), 2)
        self.assertLessEqual(sum(proc.wait_timeouts), budget + 1e-9)

    def test_terminate_process_does_not_kill_after_sigterm_finishes_past_budget(self):
        import time

        class SlowTerminatedProcess:
            def __init__(self):
                self.returncode = None
                self.killed = False
                self.wait_calls = 0

            def poll(self):
                return self.returncode

            def terminate(self):
                # Model a child that exits cleanly just after the shared
                # 50 ms stop budget has elapsed.
                time.sleep(0.06)
                self.returncode = 0

            def kill(self):
                self.killed = True
                self.returncode = -9

            def wait(self, timeout=None):
                self.wait_calls += 1
                return self.returncode

        proc = SlowTerminatedProcess()
        self.backend._terminate_process(proc, timeout=0.05)

        self.assertEqual(proc.poll(), 0)
        self.assertFalse(proc.killed, "SIGKILL must not target an already-exited child")
        self.assertEqual(proc.wait_calls, 0)

    def test_d7_shell_launchers_pass_bash_syntax_check(self):
        repo_root = Path(__file__).resolve().parents[3]
        for relative in (
            "kernel/policy_service/run-scx.sh",
            "kernel/policy_service/verify-d7-real.sh",
            "kernel/scx/build-scx-v1.0.10.sh",
        ):
            script = repo_root / relative
            result = subprocess.run(
                ["bash", "-n", str(script)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, f"{relative}: {result.stderr}")

    def test_unknown_external_scheduler_is_never_unloaded_or_replaced(self):
        self.state_file.write_text("enabled\n", encoding="utf-8")
        self.ops_file.write_text("foreign\n", encoding="utf-8")
        other = self.make_backend()
        try:
            self.assertEqual(other.apply("scx_simple", {})["error"]["code"], "E_BUSY")
            self.assertEqual(other.unload()["error"]["code"], "E_BUSY")
            self.assertEqual(self.state_file.read_text(encoding="utf-8").strip(), "enabled")
        finally:
            other.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
