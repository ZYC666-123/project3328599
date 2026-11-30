# SPDX-License-Identifier: Apache-2.0
"""Contract tests: the same cases run against MockBackend, the fake HTTP
service, and (optionally) the real policy_service via ACE_POLICY_SOCK.
"""

from __future__ import annotations

import os
import unittest

from agent.backend import BackendError, HttpBackend, MockBackend
from agent.models import ErrorCode
from tests.contract.fake_policy_service import FakePolicyService


class BackendContract:
    def setUp(self) -> None:
        self.backend = self.make_backend()
        try:
            self.backend.unload()
        except BackendError:
            pass

    def make_backend(self):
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
        first = self.backend.apply("scx_rusty", {"slice_us": 1000})
        self.assertTrue(first.ok, first.error)
        second = self.backend.apply("scx_rusty", {"slice_us": 1000})
        self.assertTrue(second.ok, second.error)
        self.assertEqual(second.switch_ms, 0)

    def test_apply_unknown_policy(self) -> None:
        result = self.backend.apply("scx_nope", {})
        self.assertFalse(result.ok)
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


class TestMockBackend(BackendContract, unittest.TestCase):
    def make_backend(self) -> MockBackend:
        return MockBackend(switch_ms=0)

    def test_unsupported_kernel(self) -> None:
        backend = MockBackend(supported=False)
        result = backend.apply("scx_simple", {})
        self.assertFalse(result.ok)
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


@unittest.skipUnless(os.environ.get("ACE_POLICY_SOCK"), "ACE_POLICY_SOCK not set")
class TestRealPolicyService(BackendContract, unittest.TestCase):
    def make_backend(self) -> HttpBackend:
        return HttpBackend(f"unix://{os.environ['ACE_POLICY_SOCK']}", timeout=3.0)
