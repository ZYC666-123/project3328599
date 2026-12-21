# SPDX-License-Identifier: Apache-2.0
"""Agent-side integration against the real policy_service process.

The contract suite skips its real-service matrix unless ACE_POLICY_SOCK is set.
These tests start the repo's service on a temporary Unix socket, so the normal
CI run exercises the agent -> real service path without touching the contract.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from agent.backend import BackendError, HttpBackend
from agent.decisions import DecisionLog, replay
from agent.loop import AgentLoop
from agent.models import ErrorCode, Observation
from agent.observer import SimulatedObserver
from agent.router import Router, RouterConfig
from agent.validation import validate_decisions

ROOT = Path(__file__).resolve().parents[1]
REAL_SERVER = ROOT / "kernel" / "policy_service" / "server.py"


class RealPolicyService:
    def __init__(self, *args: str):
        if not REAL_SERVER.exists():
            raise unittest.SkipTest("kernel/policy_service/server.py is not available")
        self._dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self._dir.name, "policy.sock")
        self._args = args
        self._proc: subprocess.Popen | None = None

    def __enter__(self) -> "RealPolicyService":
        self._proc = subprocess.Popen(
            [
                sys.executable,
                str(REAL_SERVER),
                "--transport",
                "unix",
                "--socket",
                self.path,
                "--log-file",
                os.path.join(self._dir.name, "service.log"),
                *self._args,
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        probe = self.backend(timeout=1.0)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if self._proc.poll() is not None:
                output = self._proc.stdout.read() if self._proc.stdout else ""
                raise RuntimeError(f"policy_service exited early: {output}")
            try:
                probe.status()
                return self
            except BackendError:
                time.sleep(0.05)
        raise RuntimeError("policy_service did not become ready in time")

    def __exit__(self, *exc_info) -> bool:
        if self._proc is not None:
            self._proc.terminate()
            try:
                self._proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self._proc.kill()
                self._proc.wait()
            if self._proc.stdout is not None:
                self._proc.stdout.close()
        self._dir.cleanup()
        return False

    def backend(self, timeout: float = 2.0) -> HttpBackend:
        return HttpBackend(f"unix://{self.path}", timeout=timeout)


class SequenceObserver:
    def __init__(self, observations: list[Observation]):
        self._observations = list(observations)

    def next_observation(self) -> Observation | None:
        return self._observations.pop(0) if self._observations else None


class TestRealPolicyServiceContract(unittest.TestCase):
    def test_backend_contract(self) -> None:
        with RealPolicyService("--switch-ms", "0") as service:
            backend = service.backend()
            try:
                backend.unload()
            except BackendError:
                pass

            names = {policy.name for policy in backend.list_policies()}
            self.assertIn("scx_simple", names)
            self.assertIn("scx_rusty", names)

            first = backend.apply("scx_rusty", {})
            self.assertTrue(first.ok, first.error)
            self.assertEqual(first.ops, "scx_rusty")
            self.assertEqual(first.state, "enabled")

            second = backend.apply("scx_rusty", {})
            self.assertTrue(second.ok, second.error)
            self.assertEqual(second.switch_ms, 0)

            unknown = backend.apply("scx_nope", {})
            self.assertFalse(unknown.ok)
            assert unknown.error is not None
            self.assertEqual(unknown.error["code"], ErrorCode.PARAM.value)

            status = backend.status()
            self.assertEqual(status.state, "enabled")
            self.assertEqual(status.ops, "scx_rusty")
            self.assertFalse(status.fallback)

            backend.unload()
            status = backend.status()
            self.assertEqual(status.state, "disabled")
            self.assertIsNone(status.ops)


class TestLoopOverRealPolicyService(unittest.TestCase):
    def test_loop_drives_real_policy_service(self) -> None:
        with RealPolicyService("--switch-ms", "0") as service:
            with tempfile.TemporaryDirectory() as tmp:
                log = DecisionLog(Path(tmp) / "decisions.jsonl")
                loop = AgentLoop(
                    backend=service.backend(),
                    observer=SimulatedObserver(start_ts=1_700_000_000_000),
                    router=Router(),
                    log=log,
                    interval_ms=0,
                    echo=False,
                )

                stats = loop.run(steps=30, interval_s=0)

                self.assertEqual(stats.decisions, 5)
                self.assertEqual(stats.applied, 5)
                self.assertEqual(stats.failed, 0)
                self.assertFalse(stats.degraded)
                result = replay(log.path, Router())
                self.assertEqual(result.matched, result.total)

    def test_mixed_start_activates_policy_on_disabled_service(self) -> None:
        with RealPolicyService("--switch-ms", "0") as service:
            with tempfile.TemporaryDirectory() as tmp:
                log = DecisionLog(Path(tmp) / "decisions.jsonl")
                config = RouterConfig.from_dict({"policy_map": {"mixed": "scx_rusty"}})
                mixed = [
                    Observation(
                        ts=1_700_000_000_000 + i * 1000,
                        util=0.55,
                        nr_running=3.5,
                        runq_p99_us=1200,
                    )
                    for i in range(4)
                ]
                loop = AgentLoop(
                    backend=service.backend(),
                    observer=SequenceObserver(mixed),
                    router=Router(config),
                    log=log,
                    interval_ms=0,
                    echo=False,
                )

                stats = loop.run(steps=4, interval_s=0)

                self.assertEqual(stats.decisions, 1)
                self.assertEqual(stats.applied, 1)
                self.assertEqual(stats.failed, 0)
                self.assertEqual(validate_decisions(log.path)["errors"], [])
                status = service.backend().status()
                self.assertEqual(status.state, "enabled")
                self.assertEqual(status.ops, "scx_rusty")
                result = replay(log.path, Router(RouterConfig.from_dict(
                    {"policy_map": {"mixed": "scx_rusty"}}
                )))
                self.assertEqual(result.total, 1)
                self.assertEqual(result.matched, 1)


if __name__ == "__main__":
    unittest.main()
