# SPDX-License-Identifier: Apache-2.0
"""Contract tests: the same cases run against MockBackend, the fake HTTP
service, and the real policy_service (via ACE_POLICY_SOCK or a temporary
instance started from kernel/policy_service/server.py).
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import TYPE_CHECKING

from agent.backend import BackendError, HttpBackend, MockBackend, SchedulerBackend
from agent.models import ApplyResult, ErrorCode
from tests.contract.fake_policy_service import FakePolicyService

ROOT = Path(__file__).resolve().parents[2]
REAL_SERVER = ROOT / "kernel" / "policy_service" / "server.py"

if TYPE_CHECKING:
    class _ContractBase(unittest.TestCase):
        pass
else:
    class _ContractBase:
        pass


class PolicyServiceProcess:
    """Start the repo's policy_service on a temp socket with extra flags."""

    def __init__(self, *args: str):
        if not REAL_SERVER.exists():
            raise unittest.SkipTest("kernel/policy_service/server.py is not available")
        self._dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self._dir.name, "policy.sock")
        self._args = args
        self._proc = None

    def __enter__(self) -> "PolicyServiceProcess":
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
        probe = HttpBackend(f"unix://{self.path}", timeout=1.0)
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


def assert_switching_blocks_apply(test: unittest.TestCase, backend: SchedulerBackend) -> None:
    outcome: dict[str, ApplyResult] = {}
    worker = threading.Thread(
        target=lambda: outcome.update(result=backend.apply("scx_rusty", {}))
    )
    worker.start()

    status = backend.status()
    deadline = time.monotonic() + 2
    while not status.switching and time.monotonic() < deadline:
        time.sleep(0.01)
        status = backend.status()

    test.assertTrue(status.switching, f"expected enabling, got {status.state}")
    busy = backend.apply("scx_lavd", {})
    test.assertFalse(busy.ok)
    assert busy.error is not None
    test.assertEqual(busy.error["code"], ErrorCode.BUSY.value)

    worker.join(timeout=5)
    test.assertFalse(worker.is_alive())
    first = outcome["result"]
    test.assertTrue(first.ok, first.error)
    test.assertEqual(first.ops, "scx_rusty")
    final = backend.status()
    test.assertEqual(final.state, "enabled")
    test.assertEqual(final.ops, "scx_rusty")


class BackendContract(_ContractBase):
    backend: SchedulerBackend

    def setUp(self) -> None:
        self.backend = self.make_backend()
        try:
            self.backend.unload()
        except BackendError:
            pass

    def make_backend(self) -> SchedulerBackend:
        raise NotImplementedError

    def test_list_policies_shape(self) -> None:
        policies = self.backend.list_policies()
        self.assertTrue(policies)
        names = {policy.name for policy in policies}
        self.assertIn("scx_simple", names)
        for policy in policies:
            self.assertIsInstance(policy.name, str)
            self.assertIsInstance(policy.switch_cost_ms, int)
            self.assertIsInstance(policy.params_schema, dict)

    def test_apply_success(self) -> None:
        result = self.backend.apply("scx_rusty", {})
        self.assertTrue(result.ok, result.error)
        self.assertEqual(result.ops, "scx_rusty")
        self.assertEqual(result.state, "enabled")
        self.assertIsNotNone(result.switch_ms)

    def test_apply_is_idempotent(self) -> None:
        # Empty params is the only portable choice: D7 rejects non-empty params
        # because every advertised policy has an empty params_schema.
        first = self.backend.apply("scx_rusty", {})
        self.assertTrue(first.ok, first.error)
        second = self.backend.apply("scx_rusty", {})
        self.assertTrue(second.ok, second.error)
        self.assertEqual(second.switch_ms, 0)

    def test_apply_unknown_policy(self) -> None:
        result = self.backend.apply("scx_nope", {})
        self.assertFalse(result.ok)
        assert result.error is not None
        self.assertEqual(result.error["code"], ErrorCode.PARAM.value)

    def test_status_reflects_state(self) -> None:
        self.assertTrue(self.backend.apply("scx_lavd", {}).ok)
        status = self.backend.status()
        self.assertEqual(status.state, "enabled")
        self.assertEqual(status.ops, "scx_lavd")
        self.assertFalse(status.fallback)
        self.assertGreaterEqual(status.uptime_ms, 0)

    def test_unload(self) -> None:
        self.assertTrue(self.backend.apply("scx_simple", {}).ok)
        self.backend.unload()
        status = self.backend.status()
        self.assertEqual(status.state, "disabled")
        self.assertIsNone(status.ops)

    def test_default_policy_maps_to_unload(self) -> None:
        self.assertTrue(self.backend.apply("scx_simple", {}).ok)
        result = self.backend.apply("default", {})
        self.assertTrue(result.ok, result.error)
        self.assertIsNone(result.ops)
        self.assertEqual(result.state, "disabled")
        self.assertEqual(result.switch_ms, 0)
        status = self.backend.status()
        self.assertEqual(status.state, "disabled")
        self.assertIsNone(status.ops)
        again = self.backend.apply("default", {})
        self.assertTrue(again.ok, again.error)
        self.assertEqual(again.switch_ms, 0)

    def test_default_policy_rejects_params(self) -> None:
        result = self.backend.apply("default", {"slice_us": 1000})
        self.assertFalse(result.ok)
        assert result.error is not None
        self.assertEqual(result.error["code"], ErrorCode.PARAM.value)


class TestMockBackend(BackendContract, unittest.TestCase):
    def make_backend(self) -> MockBackend:
        return MockBackend(switch_ms=0)

    def test_unsupported_kernel(self) -> None:
        backend = MockBackend(supported=False)
        result = backend.apply("scx_simple", {})
        self.assertFalse(result.ok)
        assert result.error is not None
        self.assertEqual(result.error["code"], ErrorCode.NOT_SUPPORTED.value)

    def test_watchdog_fallback_is_observable_and_cleared_by_apply(self) -> None:
        backend = MockBackend(switch_ms=0)
        self.assertTrue(backend.apply("scx_simple", {}).ok)
        backend.inject_fallback()
        status = backend.status()
        self.assertTrue(status.fallback)
        self.assertEqual(status.state, "disabled")
        self.assertTrue(backend.apply("scx_rusty", {}).ok)
        self.assertFalse(backend.status().fallback)

    def test_watchdog_fallback_is_preserved_by_unload(self) -> None:
        backend = MockBackend(switch_ms=0)
        self.assertTrue(backend.apply("scx_simple", {}).ok)
        backend.inject_fallback()
        backend.unload()
        status = backend.status()
        self.assertEqual(status.state, "disabled")
        self.assertTrue(status.fallback)

    def test_default_policy_preserves_fallback(self) -> None:
        backend = MockBackend(switch_ms=0)
        self.assertTrue(backend.apply("scx_simple", {}).ok)
        backend.inject_fallback()
        result = backend.apply("default", {})
        self.assertTrue(result.ok, result.error)
        status = backend.status()
        self.assertEqual(status.state, "disabled")
        self.assertTrue(status.fallback)
        self.assertTrue(backend.apply("scx_rusty", {}).ok)
        self.assertFalse(backend.status().fallback)


class TestMockBackendSwitching(unittest.TestCase):
    def test_apply_during_switch_is_busy(self) -> None:
        assert_switching_blocks_apply(self, MockBackend(switch_ms=600))


class TestHttpBackendContract(BackendContract, unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.service = FakePolicyService()
        cls.service.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.service.close()

    def make_backend(self) -> HttpBackend:
        return HttpBackend(f"unix://{self.service.path}", timeout=2.0)


class TestHttpBackendErrors(unittest.TestCase):
    def test_unreachable_service_raises(self) -> None:
        backend = HttpBackend("unix:///tmp/ace-no-such-socket.sock", timeout=0.5)
        with self.assertRaises(BackendError):
            backend.status()


class TestHttpBackendSwitching(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.service = FakePolicyService(switch_ms=600)
        cls.service.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.service.close()

    def test_apply_during_switch_is_busy(self) -> None:
        backend = HttpBackend(f"unix://{self.service.path}", timeout=3.0)
        assert_switching_blocks_apply(self, backend)


class TestHttpBackendFallback(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.service = FakePolicyService()
        cls.service.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.service.close()

    def test_fallback_is_visible_and_cleared_by_apply(self) -> None:
        backend = HttpBackend(f"unix://{self.service.path}", timeout=2.0)
        self.service.backend.inject_fallback()
        status = backend.status()
        self.assertTrue(status.fallback)
        self.assertEqual(status.state, "disabled")
        self.assertTrue(backend.apply("scx_simple", {}).ok)
        self.assertFalse(backend.status().fallback)


@unittest.skipUnless(os.environ.get("ACE_POLICY_SOCK"), "ACE_POLICY_SOCK not set")
class TestRealPolicyService(BackendContract, unittest.TestCase):
    def make_backend(self) -> HttpBackend:
        return HttpBackend(f"unix://{os.environ['ACE_POLICY_SOCK']}", timeout=3.0)


class TestRealPolicyServiceSwitching(unittest.TestCase):
    """The default service switches instantly, so start it slowly on purpose."""

    def test_apply_during_switch_is_busy(self) -> None:
        with PolicyServiceProcess("--switch-ms", "600") as service:
            backend = HttpBackend(f"unix://{service.path}", timeout=3.0)
            backend.unload()
            assert_switching_blocks_apply(self, backend)


class TestRealPolicyServiceFallback(unittest.TestCase):
    def test_fallback_is_visible_and_cleared_by_apply(self) -> None:
        with PolicyServiceProcess(
            "--switch-ms", "0", "--fallback-on-start"
        ) as service:
            backend = HttpBackend(f"unix://{service.path}", timeout=3.0)
            status = backend.status()
            self.assertTrue(status.fallback)
            self.assertEqual(status.state, "disabled")
            result = backend.apply("scx_simple", {})
            self.assertTrue(result.ok, result.error)
            status = backend.status()
            self.assertFalse(status.fallback)
            self.assertEqual(status.state, "enabled")

    def test_fallback_is_preserved_by_unload_and_cleared_by_apply(self) -> None:
        with PolicyServiceProcess(
            "--switch-ms", "0", "--fallback-on-start"
        ) as service:
            backend = HttpBackend(f"unix://{service.path}", timeout=3.0)
            self.assertTrue(backend.status().fallback)
            backend.unload()
            status = backend.status()
            self.assertEqual(status.state, "disabled")
            self.assertTrue(status.fallback)
            result = backend.apply("scx_simple", {})
            self.assertTrue(result.ok, result.error)
            self.assertFalse(backend.status().fallback)

    def test_failed_apply_preserves_fallback(self) -> None:
        with PolicyServiceProcess(
            "--switch-ms", "0", "--fallback-on-start", "--fail-policy", "scx_rusty"
        ) as service:
            backend = HttpBackend(f"unix://{service.path}", timeout=3.0)
            self.assertTrue(backend.status().fallback)
            failed = backend.apply("scx_rusty", {})
            self.assertFalse(failed.ok)
            assert failed.error is not None
            self.assertEqual(failed.error["code"], ErrorCode.LOAD_FAIL.value)
            status = backend.status()
            self.assertEqual(status.state, "disabled")
            self.assertTrue(status.fallback)
            self.assertTrue(backend.apply("scx_simple", {}).ok)
            self.assertFalse(backend.status().fallback)


class TestRealPolicyServiceErrors(unittest.TestCase):
    def test_unsupported_kernel_is_structured(self) -> None:
        with PolicyServiceProcess("--switch-ms", "0", "--unsupported") as service:
            backend = HttpBackend(f"unix://{service.path}", timeout=3.0)
            result = backend.apply("scx_simple", {})
            self.assertFalse(result.ok)
            assert result.error is not None
            self.assertEqual(result.error["code"], ErrorCode.NOT_SUPPORTED.value)

    def test_failed_apply_rolls_back_to_previous_policy(self) -> None:
        with PolicyServiceProcess(
            "--switch-ms", "0", "--fail-policy", "scx_lavd"
        ) as service:
            backend = HttpBackend(f"unix://{service.path}", timeout=3.0)
            self.assertTrue(backend.apply("scx_rusty", {}).ok)
            failed = backend.apply("scx_lavd", {})
            self.assertFalse(failed.ok)
            assert failed.error is not None
            self.assertEqual(failed.error["code"], ErrorCode.LOAD_FAIL.value)
            status = backend.status()
            self.assertEqual(status.state, "enabled")
            self.assertEqual(status.ops, "scx_rusty")
