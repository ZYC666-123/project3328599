# SPDX-License-Identifier: Apache-2.0
"""Opt-in real sched_ext backend for the D7 policy_service.

The service owns only scheduler processes it started. It never shells out, never
accepts arbitrary executable paths from HTTP, and never unloads an unknown
scheduler. Real kernel operations require root and are enabled explicitly by
the server CLI.
"""
from __future__ import annotations

import copy
import json
import logging
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable

LOG = logging.getLogger("ace.policy_service.scx")

# Only explicitly listed schedulers can be launched by the real backend.
_POLICY_META = {
    "scx_simple": {"version": "1.0", "switch_cost_ms": 500},
    "scx_rusty": {"version": "1.0", "switch_cost_ms": 300},
    "scx_lavd": {"version": "1.0", "switch_cost_ms": 400},
    "scx_bpfland": {"version": "1.0", "switch_cost_ms": 350},
    "scx_ace": {"version": "0.1", "switch_cost_ms": 450},
}

_ACE_PROPERTIES = {
    "slice_us": {"type": "integer", "minimum": 500, "maximum": 50000, "default": 4000},
    "preempt_us": {"type": "integer", "minimum": 0, "maximum": 50000, "default": 0},
    "affinity": {"type": "string", "enum": ["none", "llc"], "default": "none"},
}


def ace_schema():
    # Concrete parameter sets, not additional executable names or router defaults.
    return {
        "type": "object", "properties": copy.deepcopy(_ACE_PROPERTIES),
        "additionalProperties": False,
        "x-ace-presets": {
            f"slice-{ms}ms": {"slice_us": ms * 1000, "preempt_us": 0, "affinity": "none"}
            for ms in (1, 2, 4, 8, 16)
        },
    }


def _normalize_params(policy, params):
    if not isinstance(params, dict):
        raise ValueError("params must be an object")
    if policy != "scx_ace":
        if params:
            raise ValueError("policy accepts only empty params")
        return {}
    if params.keys() - _ACE_PROPERTIES.keys():
        raise ValueError("unknown scx_ace parameter")
    values = {k: params.get(k, spec["default"]) for k, spec in _ACE_PROPERTIES.items()}
    for key in ("slice_us", "preempt_us"):
        value, spec = values[key], _ACE_PROPERTIES[key]
        if type(value) is not int or not spec["minimum"] <= value <= spec["maximum"]:
            raise ValueError(f"invalid {key}")
    if values["preempt_us"] > values["slice_us"] or values["affinity"] not in ("none", "llc"):
        raise ValueError("preempt_us must be <= slice_us and affinity must be none or llc")
    return values


def _error(code: str, message: str) -> dict:
    return {"ok": False, "error": {"code": code, "message": message}}


class ScxBackend:
    """Supervise scx userspace schedulers and expose the D2 HTTP contract."""

    def __init__(
        self,
        *,
        bin_dir: str = "/usr/bin",
        sysfs_root: str = "/sys/kernel/sched_ext",
        btf_path: str = "/sys/kernel/btf/vmlinux",
        expected_kernel: str | None = "6.12.119",
        log_dir: str = "/var/log/ace/scx",
        startup_timeout: float = 2.0,
        stop_timeout: float | None = None,
        poll_interval: float = 0.1,
        watchdog_interval: float = 0.5,
        popen_factory: Callable = subprocess.Popen,
        kernel_release: str | None = None,
        require_root: bool = True,
        start_monitor: bool = True,
    ):
        if require_root and os.geteuid() != 0:
            raise PermissionError("real sched_ext backend must run as root")
        # LAVD can detach before all its userspace threads have exited.
        # Only standalone unload gets the longer default. Explicit operator
        # overrides and the shared apply/rollback deadline remain authoritative.
        self._default_stop_budget = stop_timeout is None
        self.lavd_unload_timeout = 2.0 if stop_timeout is None else stop_timeout
        if stop_timeout is None:
            stop_timeout = 0.5
        if startup_timeout <= 0 or stop_timeout <= 0 or poll_interval <= 0:
            raise ValueError("timeouts and poll_interval must be positive")

        self.bin_dir = Path(bin_dir) if bin_dir else None
        self.enable_ace = os.getenv("ACE_ENABLE_SCX_ACE") == "1"
        self.sysfs_root = Path(sysfs_root)
        self.btf_path = Path(btf_path)
        self.expected_kernel = expected_kernel
        self.kernel_release = kernel_release or os.uname().release
        self.log_dir = Path(log_dir)
        self.startup_timeout = startup_timeout
        self.stop_timeout = stop_timeout
        self.poll_interval = poll_interval
        self.watchdog_interval = watchdog_interval
        self._popen = popen_factory

        self._lock = threading.RLock()
        self._state = "disabled"
        self._proc = None
        self._log_handle = None
        self._active_policy: str | None = None
        self._active_params: dict = {}
        self._enabled_at: float | None = None
        self._fallback = False
        self._external_active = self._kernel_state() == "enabled"
        self._external_ops = self._kernel_ops() if self._external_active else None
        self._stop_monitor = threading.Event()
        self._monitor: threading.Thread | None = None

        if self._external_active:
            # Never take over or unload a scheduler started by another owner.
            LOG.warning(
                "sched_ext already enabled by external owner (ops=%s); refusing control",
                self._external_ops,
            )
        self._event("monitor_config", enabled=start_monitor, interval_s=watchdog_interval,
                    startup_timeout_s=startup_timeout, stop_timeout_s=stop_timeout,
                    lavd_unload_timeout_s=self.lavd_unload_timeout)
        if start_monitor:
            self._monitor = threading.Thread(
                target=self._monitor_loop,
                name="ace-scx-watchdog",
                daemon=True,
            )
            self._monitor.start()

    def _event(self, event, **fields):
        LOG.info("scx_event %s", json.dumps({
            "ts_ns": time.time_ns(), "monotonic_ns": time.monotonic_ns(),
            "service_pid": os.getpid(), "event": event,
            "policy": self._active_policy, "pid": getattr(self._proc, "pid", None),
            **fields,
        }, sort_keys=True))

    @staticmethod
    def _read(path: Path) -> str | None:
        try:
            return path.read_text(encoding="utf-8").strip()
        except OSError:
            return None

    def _kernel_state(self) -> str | None:
        return self._read(self.sysfs_root / "state")

    def _kernel_ops(self) -> str | None:
        raw = self._read(self.sysfs_root / "root" / "ops")
        if not raw:
            return None
        if raw.startswith("scx_"):
            return raw
        candidate = f"scx_{raw}"
        return candidate if candidate in _POLICY_META else raw

    def _support_error(self) -> str | None:
        if self.expected_kernel and not self.kernel_release.startswith(self.expected_kernel):
            return (
                f"kernel {self.kernel_release} does not match required "
                f"{self.expected_kernel}; use the project's 6.12.119 kernel"
            )
        if not (self.sysfs_root / "state").is_file():
            return f"{self.sysfs_root}/state is missing; sched_ext is not available"
        if not self.btf_path.is_file():
            return f"{self.btf_path} is missing; kernel BTF is required"
        if self._kernel_state() not in {"enabled", "disabled"}:
            return "sched_ext state is unreadable or in an unknown state"
        return None

    def _binary(self, policy: str) -> str | None:
        if policy not in _POLICY_META:
            return None
        if policy == "scx_ace" and not self.enable_ace:
            return None
        candidate = self.bin_dir / policy if self.bin_dir else None
        if policy in {"scx_lavd", "scx_bpfland"} and candidate and not candidate.is_file():
            return None
        found = str(candidate) if candidate and candidate.is_file() else shutil.which(policy)
        if not found:
            return None
        resolved = Path(found).resolve()
        if not resolved.is_file() or not os.access(resolved, os.X_OK):
            return None
        return str(resolved)

    def policies(self) -> list[dict]:
        result = []
        for name, meta in _POLICY_META.items():
            if self._binary(name):
                result.append(
                    {
                        "name": name,
                        "version": meta["version"],
                        "switch_cost_ms": meta["switch_cost_ms"],
                        "params_schema": ace_schema() if name == "scx_ace" else {},
                    }
                )
        return result

    def _close_log(self) -> None:
        handle, self._log_handle = self._log_handle, None
        if handle is not None:
            try:
                handle.close()
            except OSError:
                pass

    def _terminate_process(self, proc, timeout: float | None = None, *, lavd_grace=False) -> None:
        """Stop a scheduler process within one shared time budget.

        Reserve part of the budget for SIGKILL and the caller's sysfs detach
        check. A timed-out graceful wait must not consume the same timeout a
        second time after SIGKILL.
        """
        if proc is None or proc.poll() is not None:
            return
        budget = self.stop_timeout if timeout is None else max(0.0, timeout)
        deadline = time.monotonic() + budget
        try:
            proc.terminate()
        except ProcessLookupError:
            return

        # Record the available budget even when SIGTERM completed synchronously.
        # LAVD v1.0.10 checks its shutdown flag around a 1s recv_timeout.
        # Keep 400ms for escalation and detach, even if SIGTERM itself was slow.
        if lavd_grace:
            grace = max(0.0, deadline - time.monotonic() - 0.4)
            self._event("term_wait", grace_s=grace, reserve_s=0.4)
        # SIGTERM may finish the child while terminate() itself consumes the
        # remaining stop budget. Check before escalating: an already-exited
        # process must never receive SIGKILL merely because the 50 ms budget
        # expired during terminate().
        if proc.poll() is not None:
            return

        remaining = max(0.0, deadline - time.monotonic())
        graceful_wait = max(0.0, remaining - 0.4) if lavd_grace else remaining * 0.5
        if graceful_wait > 0:
            try:
                proc.wait(timeout=graceful_wait)
                return
            except subprocess.TimeoutExpired:
                pass
            except ProcessLookupError:
                return

        # Exit may race the TimeoutExpired boundary. poll() also reaps.
        if proc.poll() is not None:
            return
        try:
            self._event("kill_requested", signal="SIGKILL")
            proc.kill()
        except ProcessLookupError:
            return

        # Do not block past the shared deadline; leave the rest to the
        # caller so it can confirm /sys/kernel/sched_ext/state == disabled.
        remaining = max(0.0, deadline - time.monotonic())
        kill_wait = remaining * 0.5
        if kill_wait > 0:
            try:
                proc.wait(timeout=kill_wait)
            except subprocess.TimeoutExpired:
                LOG.error("scheduler process remained after SIGKILL")
            except ProcessLookupError:
                pass
        if proc.poll() is None:
            LOG.error("scheduler process is still alive after SIGKILL")

    def _wait_kernel_state(self, expected: str, timeout: float) -> bool:
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            if self._kernel_state() == expected:
                return True
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            time.sleep(min(self.poll_interval, remaining))

    def _mark_pending(self, proc):
        self._state = ("disabling" if proc.poll() is None and self._kernel_state() == "disabled"
                       else "enabled")

    def _finish_stop(self, proc, deadline):
        """Only release ownership after both kernel detach and child reaping."""
        # A child may already be waitable while sysfs is still transitioning.
        # Reap first, then use only the remaining budget for detach.
        if proc.poll() is None:
            try:
                proc.wait(timeout=max(0.0, deadline - time.monotonic()))
            except (subprocess.TimeoutExpired, ProcessLookupError):
                pass
        if proc.poll() is None:
            self._event("reap_pending", detached=self._kernel_state() == "disabled")
            return False
        return self._wait_kernel_state("disabled", max(0.0, deadline - time.monotonic()))

    def _clear_owned(self) -> None:
        self._proc = None
        self._active_policy = None
        self._active_params = {}
        self._enabled_at = None
        self._close_log()

    def _stop_owned_locked(self, timeout: float | None = None, *, reason: str) -> bool:
        proc = self._proc
        if proc is None:
            return self._kernel_state() == "disabled"
        budget = self.stop_timeout if timeout is None else max(0.0, timeout)
        if timeout is None and self._active_policy == "scx_lavd":
            budget = self.lavd_unload_timeout
        started = time.monotonic()
        deadline = started + budget
        self._event("stop_requested", reason=reason, exit_before=proc.poll(), budget_s=budget)
        self._state = "disabling"
        lavd_grace = (timeout is None and self._default_stop_budget
                      and self._active_policy == "scx_lavd" and reason == "unload")
        self._terminate_process(proc, timeout=max(0.0, deadline - time.monotonic()),
                                lavd_grace=lavd_grace)
        self._finish_stop(proc, deadline)
        exit_code = proc.poll()
        detached = self._kernel_state() == "disabled"
        # Both may become observable at the final poll after the timed wait.
        stopped = exit_code is not None and detached
        self._event("stop_result", reason=reason, exit_code=exit_code, detached=detached,
                    elapsed_ms=int((time.monotonic() - started) * 1000),
                    reaped=exit_code is not None)
        if not stopped:
            # Keep ownership information: never launch a second scheduler while
            # the kernel still reports the previous one as active.
            self._mark_pending(proc)
            LOG.error("detach or child reaping still pending for %s", self._active_policy)
            return False
        self._clear_owned()
        self._state = "disabled"
        return True

    def _start_locked(
        self,
        policy: str,
        *,
        params: dict,
        startup_timeout: float | None = None,
        cleanup_timeout: float | None = None,
    ) -> tuple[bool, str | None, int]:
        binary = self._binary(policy)
        if not binary:
            self._state = "disabled"
            return False, f"{policy} executable not found or not executable", 0
        if self._kernel_state() != "disabled":
            self._state = "disabled"
            return False, "sched_ext is not disabled before scheduler launch", 0

        try:
            self.log_dir.mkdir(parents=True, exist_ok=True)
            log_path = self.log_dir / f"{policy}-{int(time.time())}.log"
            self._log_handle = log_path.open("ab", buffering=0)
            command = [binary]
            for key, value in params.items():
                command.extend(["--" + key.replace("_", "-"), str(value)])
            proc = self._popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=self._log_handle,
                stderr=subprocess.STDOUT,
                close_fds=True,
            )
        except OSError as exc:
            self._close_log()
            return False, f"cannot start {policy}: {exc}", 0

        self._proc = proc
        self._active_policy = policy
        self._active_params = params.copy()
        self._event("spawn", params=self._active_params)
        started = time.monotonic()
        start_budget = self.startup_timeout if startup_timeout is None else max(0.01, startup_timeout)
        cleanup_budget = self.stop_timeout if cleanup_timeout is None else max(0.01, cleanup_timeout)
        deadline = started + start_budget
        expected_ops = policy.removeprefix("scx_")

        while time.monotonic() < deadline:
            return_code = proc.poll()
            state = self._kernel_state()
            ops = self._kernel_ops()
            if return_code is None and state == "enabled" and ops in {policy, expected_ops}:
                self._state = "enabled"
                self._enabled_at = time.monotonic()
                self._fallback = False
                elapsed_ms = int((time.monotonic() - started) * 1000)
                self._event("registered", state=state, ops=ops, startup_ms=elapsed_ms)
                LOG.info("sched_ext enabled: policy=%s switch_ms=%d", policy, elapsed_ms)
                return True, None, elapsed_ms
            if return_code is not None:
                reason = f"{policy} exited before registration (exit={return_code}, state={state}, ops={ops})"
                cleanup_deadline = time.monotonic() + cleanup_budget
                self._terminate_process(proc, timeout=max(0.0, cleanup_deadline - time.monotonic()))
                stopped = self._finish_stop(proc, cleanup_deadline)
                if stopped:
                    self._clear_owned()
                    self._state = "disabled"
                else:
                    self._mark_pending(proc)
                return False, reason, int((time.monotonic() - started) * 1000)
            if state == "enabled" and ops not in {expected_ops, policy}:
                reason = f"kernel registered unexpected sched_ext ops={ops!r} for {policy}"
                cleanup_deadline = time.monotonic() + cleanup_budget
                self._terminate_process(proc, timeout=max(0.01, cleanup_deadline - time.monotonic()))
                stopped = self._finish_stop(proc, cleanup_deadline)
                if stopped:
                    self._clear_owned()
                    self._state = "disabled"
                else:
                    self._mark_pending(proc)
                return False, reason, int((time.monotonic() - started) * 1000)
            remaining = deadline - time.monotonic()
            if remaining > 0:
                time.sleep(min(self.poll_interval, remaining))

        reason = f"{policy} did not register within {start_budget:.1f}s"
        cleanup_deadline = time.monotonic() + cleanup_budget
        self._terminate_process(proc, timeout=max(0.01, cleanup_deadline - time.monotonic()))
        stopped = self._finish_stop(proc, cleanup_deadline)
        if stopped:
            self._clear_owned()
            self._state = "disabled"
        else:
            self._mark_pending(proc)
        return False, reason, int((time.monotonic() - started) * 1000)

    def _refresh_locked(self) -> None:
        if self._external_active:
            state = self._kernel_state()
            if state != "enabled":
                self._external_active = False
                self._external_ops = None
                self._state = "disabled"
            return
        if self._state == "disabling" and self._proc is not None:
            if self._proc.poll() is not None and self._kernel_state() == "disabled":
                self._event("child_reaped", exit_code=self._proc.poll())
                self._clear_owned()
                self._state = "disabled"
            return
        if self._state != "enabled" or self._proc is None:
            return

        proc = self._proc
        return_code = proc.poll()
        state = self._kernel_state()
        ops = self._kernel_ops()
        expected = self._active_policy
        expected_ops = expected.removeprefix("scx_") if expected else None
        if return_code is None and state == "enabled" and ops in {expected, expected_ops}:
            return

        # Kernel watchdog / scheduler abort / unexpected process exit.
        self._fallback = True
        if return_code is not None:
            observation = "child_exited"
        elif state == "disabled":
            observation = "kernel_disabled"
        elif state == "enabled" and ops:
            observation = "ops_changed"
        else:
            observation = "sysfs_unavailable"
        self._event("fallback_observed", observation=observation, exit_code=return_code,
                    state=state, ops=ops, observer=threading.current_thread().name)
        LOG.error(
            "sched_ext fallback detected: policy=%s exit=%s state=%s ops=%s",
            expected,
            return_code,
            state,
            ops,
        )
        deadline = time.monotonic() + self.stop_timeout
        self._terminate_process(proc)
        if self._finish_stop(proc, deadline):
            self._clear_owned()
            self._state = "disabled"
        else:
            # Keep ownership information and report enabled until sysfs confirms
            # that the kernel detached; future apply calls will be rejected.
            self._mark_pending(proc)

    def _monitor_loop(self) -> None:
        while not self._stop_monitor.wait(self.watchdog_interval):
            try:
                with self._lock:
                    self._refresh_locked()
            except Exception:
                LOG.exception("sched_ext watchdog monitor failed")

    def status(self) -> dict:
        with self._lock:
            self._refresh_locked()
            if self._external_active:
                state = self._kernel_state() or "disabled"
                ops = self._external_ops
                uptime = 0
            else:
                state = self._state
                ops = self._active_policy if state == "enabled" else None
                uptime = (
                    max(0, int((time.monotonic() - self._enabled_at) * 1000))
                    if state == "enabled" and self._enabled_at is not None
                    else 0
                )
            return {
                "state": state,
                "ops": ops,
                "uptime_ms": uptime,
                "fallback": self._fallback,
            }

    def apply(self, policy: str, params=None) -> dict:
        if not isinstance(policy, str) or policy not in _POLICY_META or (policy == "scx_ace" and not self.enable_ace):
            return _error("E_PARAM", f"unsupported D7 policy: {policy!r}")
        if params is None:
            params = {}
        try:
            params = _normalize_params(policy, params)
        except ValueError as exc:
            return _error("E_PARAM", str(exc))

        with self._lock:
            self._refresh_locked()
            unsupported = self._support_error()
            if unsupported:
                return _error("E_NOT_SUPPORTED", unsupported)
            if self._state in {"enabling", "disabling"}:
                return _error("E_BUSY", "policy service is switching")
            if self._external_active or (
                self._proc is None and self._kernel_state() == "enabled"
            ):
                return _error("E_BUSY", "sched_ext is active but is not owned by this policy_service")
            if self._state == "enabled" and self._active_policy == policy and self._active_params == params:
                return {"ok": True, "ops": policy, "switch_ms": 0, "state": "enabled"}

            if not self._binary(policy):
                return _error("E_LOAD_FAIL", f"{policy} executable missing or not executable")
            previous = self._active_policy if self._state == "enabled" else None
            previous_params = self._active_params.copy()
            started = time.monotonic()
            deadline = started + 3.0  # frozen interface contract: apply blocks at most 3 s
            if previous:
                remaining = deadline - time.monotonic()
                if remaining <= 0.02:
                    return _error("E_BUSY", "apply budget is exhausted before stopping the previous scheduler")
                stop_budget = min(self.stop_timeout, remaining)
                if not self._stop_owned_locked(timeout=stop_budget, reason="switch"):
                    return _error("E_BUSY", "previous scheduler did not detach; refusing a second load")

            remaining = deadline - time.monotonic()
            if remaining <= 0.05:
                return _error("E_BUSY", "apply budget is exhausted before starting the target scheduler")
            cleanup_budget = min(self.stop_timeout, max(0.01, remaining * 0.2))
            startup_budget = min(self.startup_timeout, remaining - cleanup_budget)
            if startup_budget <= 0:
                return _error("E_BUSY", "no apply budget remains for scheduler startup")
            self._state = "enabling"
            ok, reason, _ = self._start_locked(
                policy,
                params=params,
                startup_timeout=startup_budget,
                cleanup_timeout=cleanup_budget,
            )
            if ok:
                elapsed = int((time.monotonic() - started) * 1000)
                return {"ok": True, "ops": policy, "switch_ms": elapsed, "state": "enabled"}

            self._event("load_failed", target=policy, previous=previous, detail=reason)
            rollback_message = ""
            remaining = deadline - time.monotonic()
            if previous and self._proc is None and self._kernel_state() == "disabled" and remaining > 0.1:
                rollback_cleanup = min(self.stop_timeout, max(0.05, remaining * 0.2))
                rollback_startup = min(self.startup_timeout, remaining - rollback_cleanup)
                if rollback_startup > 0.01:
                    self._state = "enabling"
                    restored, restore_error, _ = self._start_locked(
                        previous,
                        params=previous_params,
                        startup_timeout=rollback_startup,
                        cleanup_timeout=rollback_cleanup,
                    )
                    self._event("rollback_result", target=previous, restored=restored, detail=restore_error)
                    if restored:
                        rollback_message = f"; previous policy {previous} restored"
                        LOG.warning("policy switch failed; rolled back to %s", previous)
                    else:
                        rollback_message = f"; rollback to {previous} also failed: {restore_error}"
                        LOG.critical("policy switch and rollback both failed: %s", rollback_message)
                else:
                    rollback_message = f"; rollback to {previous} skipped because the 3 s apply budget expired"
            code = "E_BUSY" if time.monotonic() >= deadline else "E_LOAD_FAIL"
            return _error(code, f"{reason}{rollback_message}")

    def unload(self, *, reason: str = "unload") -> dict:
        with self._lock:
            self._refresh_locked()
            if self._state in {"enabling", "disabling"}:
                return _error("E_BUSY", "policy service is switching")
            if self._external_active:
                return _error("E_BUSY", "refusing to unload a scheduler owned by another process")
            if self._proc is not None and not self._stop_owned_locked(reason=reason):
                return _error("E_BUSY", "kernel detach or child reap pending; scheduler remains owned")
            state, ops = self._kernel_state(), self._kernel_ops()
            if state != "disabled" or ops is not None:
                self._event("unload_not_confirmed", reason=reason, state=state, ops=ops)
                return _error("E_BUSY", "kernel did not confirm default scheduling")
            self._state = "disabled"
            self._event("unload_confirmed", reason=reason, state=state, ops=ops,
                        fallback=self._fallback)
            return {"ok": True, "state": "disabled"}

    def close(self) -> None:
        self._stop_monitor.set()
        if self._monitor is not None and self._monitor is not threading.current_thread():
            self._monitor.join(timeout=max(1.0, self.watchdog_interval * 2))
        if self._external_active:
            return
        # A rejected kernel cannot apply a policy. Do not issue an unload
        # on shutdown when sched_ext itself is absent. Keep errors on a
        # supported host, unreadable sysfs or pending child ownership.
        if (self.expected_kernel and not self.kernel_release.startswith(self.expected_kernel)
                and self._proc is None and self._state == "disabled" and not self._fallback):
            try:
                self.sysfs_root.stat()
            except FileNotFoundError:
                self._event("shutdown_no_sched_ext", kernel=self.kernel_release)
                return
            except OSError:
                pass
        try:
            result = self.unload(reason="shutdown")
            if not result.get("ok"):
                LOG.error("policy_service shutdown could not unload scheduler: %s", result)
        except Exception:
            LOG.exception("policy_service shutdown cleanup failed")
