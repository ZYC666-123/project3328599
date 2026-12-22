# SPDX-License-Identifier: Apache-2.0
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scx_ace"))
from fixed_trial import candidates, trial
from scx_backend import _normalize_params
import socketserver
from unittest.mock import patch

# Only the in-memory backend is used. Windows lacks UnixStreamServer.
with patch.object(socketserver, "UnixStreamServer",
                  getattr(socketserver, "UnixStreamServer", socketserver.TCPServer), create=True):
    from server import PolicyBackend


class Readback:
    def __init__(self, backend):
        self.backend = backend

    def __truediv__(self, key):
        class Field:
            def read_text(inner):
                status = self.backend.status()
                return status["state"] if key == "state" else (status["ops"] or "")
        return Field()


class TrialTests(unittest.TestCase):
    def setUp(self):
        self.backend = PolicyBackend(switch_ms=0)
        self.root = Readback(self.backend)
        self.calls = []

    def api(self, endpoint, body=None):
        self.calls.append(endpoint)
        return getattr(self.backend, endpoint)(**(body or {}))

    def test_candidates_and_recovery(self):
        for name, request in candidates().items():
            with self.subTest(name=name):
                def workload():
                    self.assertEqual(self.backend.status()["ops"],
                                     request["policy"] if request else None)
                trial(request, self.api, workload, self.root)
                self.assertEqual(self.backend.status()["state"], "disabled")

    def test_schema(self):
        presets = self.backend.policies()[-1]["params_schema"]["x-ace-presets"]
        self.assertEqual([p["slice_us"] for p in presets.values()], [1000, 2000, 4000, 8000, 16000])
        for params in presets.values():
            self.assertEqual(_normalize_params("scx_ace", params), params)
        self.assertEqual(self.backend.apply("scx_ace", {"slice_us": True})["error"]["code"], "E_PARAM")

    def test_preexisting_scheduler(self):
        self.backend.apply("scx_simple")
        with self.assertRaises(RuntimeError):
            trial(candidates()["slice-1ms"], self.api, self.fail, self.root)
        self.assertEqual(self.calls, ["status"])

    def test_workload_failure_still_unloads(self):
        def fail_workload():
            raise RuntimeError("workload failed")

        with self.assertRaisesRegex(RuntimeError, "workload failed"):
            trial(candidates()["slice-4ms"], self.api,
                  fail_workload, self.root)
        self.assertEqual(self.calls[-2:], ["unload", "status"])

    def test_rejected_apply_does_not_unload(self):
        self.backend = PolicyBackend(switch_ms=0, fail_policies={"scx_ace"})
        with self.assertRaisesRegex(RuntimeError, "apply failed"):
            trial(candidates()["slice-2ms"], self.api, self.fail, self.root)
        self.assertNotIn("unload", self.calls)

    def test_fallback_fails_closed(self):
        with self.assertRaises(RuntimeError):
            trial(candidates()["scx_rusty"], self.api, self.backend.inject_fallback, self.root)
        self.assertTrue(self.backend.status()["fallback"])
