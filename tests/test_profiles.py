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
# default = 卸载到内核默认调度器，属于合法候选（映射为 POST /unload）。
ALLOWED_POLICIES = D7_POLICIES | {"default"}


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
            self.assertIn(policy, ALLOWED_POLICIES, f"{load_class} -> {policy}")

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

    def test_calibrated_idle_exit_hysteresis(self) -> None:
        config = router_config_from_profile(self.profile)
        self.assertAlmostEqual(config.idle_enter_util, 0.10)
        self.assertAlmostEqual(config.idle_exit_util, 0.12)
        self.assertAlmostEqual(config.idle_exit_runq_us, 4000.0)

    def test_default_policy_is_the_incumbent_for_regressing_classes(self) -> None:
        config = router_config_from_profile(self.profile)
        self.assertEqual(config.policy_map["latency"], "default")
        self.assertEqual(config.policy_map["mixed"], "default")
        self.assertEqual(config.policy_map["idle"], "default")
        self.assertEqual(config.policy_map["throughput"], "scx_rusty")

    def test_l2_verification_enabled_and_calibrated(self) -> None:
        profile = self.profile
        verification = profile["verification"]
        self.assertTrue(verification["enabled"])
        self.assertEqual(verification["warmup_windows"], 1)
        self.assertEqual(verification["sample_windows"], 3)
        self.assertEqual(verification["max_regression_pct"], 15)
        self.assertEqual(verification["runq_floor_us"], 2500)
        self.assertEqual(verification["retry_cooldown_ms"], 60000)
        # 负收益恢复只要求不劣化超过 max_regression_pct；min_improvement_pct 保持默认 0。
        self.assertEqual(verification.get("min_improvement_pct", 0), 0)


class DegradedProfileTest(unittest.TestCase):
    def test_stock_kernel_profile_stays_offline_reproducible(self) -> None:
        profile = load_profile(PROFILES / "l2-degraded.yaml")
        self.assertEqual(profile["mode"], "l2-degraded")
        self.assertEqual(profile["backend"]["kind"], "mock")
        self.assertFalse(profile["backend"]["mock_supported"])
        self.assertEqual(profile["observer"]["kind"], "simulated")


if __name__ == "__main__":
    unittest.main()
