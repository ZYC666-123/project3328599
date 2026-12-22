# SPDX-License-Identifier: Apache-2.0
"""Profile files must match the policies the D7 service actually manages."""

from __future__ import annotations

import unittest
from pathlib import Path

from agent.profile import (
    decisions_path,
    load_profile,
    observer_from_profile,
    router_config_from_profile,
    router_from_profile,
)
from agent.observer import JsonlObserver

ROOT = Path(__file__).resolve().parents[1]
PROFILES = ROOT / "config" / "profiles"

D7_POLICIES = {"scx_simple", "scx_rusty"}


class L2ProfileTest(unittest.TestCase):
    def setUp(self) -> None:
        self.profile = load_profile(PROFILES / "l2.yaml")

    def test_mode_and_decisions_path(self) -> None:
        self.assertEqual(self.profile["mode"], "l2")
        self.assertEqual(decisions_path(self.profile), Path("results/decisions-l2.jsonl"))

    def test_policy_map_stays_inside_d7_allowlist(self) -> None:
        config = router_config_from_profile(self.profile)
        self.assertEqual(set(config.policy_map), {"idle", "latency", "throughput", "mixed"})
        for load_class, policy in config.policy_map.items():
            self.assertIn(policy, D7_POLICIES, f"{load_class} -> {policy}")

    def test_learning_candidates_stay_inside_d7_allowlist(self) -> None:
        config = router_config_from_profile(self.profile)
        self.assertFalse(config.learning.enabled)
        self.assertTrue(config.learning.candidates)
        for load_class, policies in config.learning.candidates.items():
            self.assertTrue(set(policies) <= D7_POLICIES, load_class)

    def test_observer_is_jsonl_at_runtime_path(self) -> None:
        observer = observer_from_profile(self.profile)
        self.assertIsInstance(observer, JsonlObserver)
        assert isinstance(observer, JsonlObserver)
        self.assertEqual(
            self.profile["observer"]["path"], "/var/lib/ace/observations.jsonl"
        )
        self.assertEqual(observer.diagnostics()["kind"], "jsonl")

    def test_backend_targets_policy_service_socket(self) -> None:
        backend = self.profile["backend"]
        self.assertEqual(backend["kind"], "unix")
        self.assertEqual(backend["address"], "unix:///run/ace/policy.sock")

    def test_router_uses_observer_workload_cgroup_scope(self) -> None:
        config = router_config_from_profile(self.profile)
        self.assertTrue(config.workload_scope.enabled)
        self.assertEqual(config.workload_scope.cgroup_name, "ace-workload.scope")
        router = router_from_profile(self.profile)
        self.assertEqual(router.effective_cpus, 16)


class DegradedProfileTest(unittest.TestCase):
    def test_stock_kernel_profile_stays_offline_reproducible(self) -> None:
        profile = load_profile(PROFILES / "l2-degraded.yaml")
        self.assertEqual(profile["mode"], "l2-degraded")
        self.assertEqual(profile["backend"]["kind"], "mock")
        self.assertFalse(profile["backend"]["mock_supported"])
        self.assertEqual(profile["observer"]["kind"], "simulated")


if __name__ == "__main__":
    unittest.main()
