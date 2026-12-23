# SPDX-License-Identifier: Apache-2.0
"""Tests for workload-scope utilization (interface v0.8 §2.1)."""

from __future__ import annotations

import unittest

from agent.models import Observation
from agent.router import LoadClass, Router, RouterConfig
from agent.scope import WorkloadScopeConfig, cpuset_cpu_count, workload_util


def obs(util: float = 0.5, nr: float = 4.0, p99: float = 1000.0, cgroups=()) -> Observation:
    return Observation(
        ts=1000,
        util=util,
        nr_running=nr,
        runq_p99_us=p99,
        cgroups=tuple(cgroups),
    )


class TestCpusetCpuCount(unittest.TestCase):
    def test_range_and_list(self) -> None:
        self.assertEqual(cpuset_cpu_count("0-15"), 16)
        self.assertEqual(cpuset_cpu_count("0-7,16-23"), 16)
        self.assertEqual(cpuset_cpu_count("3"), 1)

    def test_invalid_or_empty(self) -> None:
        self.assertIsNone(cpuset_cpu_count(None))
        self.assertIsNone(cpuset_cpu_count(""))
        self.assertIsNone(cpuset_cpu_count("15-0"))
        self.assertIsNone(cpuset_cpu_count("abc"))


class TestWorkloadUtil(unittest.TestCase):
    def test_computes_from_usage_and_effective_cpus(self) -> None:
        o = obs(cgroups=({"name": "ace-wl", "usage_us": 8_000_000},))
        # 8 CPU-seconds / (1000 ms * 16 CPUs) = 0.5
        self.assertAlmostEqual(
            workload_util(o, effective_cpus=16, cgroup_name="ace-wl"), 0.5
        )

    def test_single_cgroup_without_name(self) -> None:
        o = obs(cgroups=({"name": "ace-wl", "usage_us": 8_000_000},))
        self.assertAlmostEqual(workload_util(o, effective_cpus=16), 0.5)

    def test_missing_measurement_returns_none_not_zero(self) -> None:
        self.assertIsNone(workload_util(obs(cgroups=()), effective_cpus=16))
        o = obs(cgroups=({"name": "other", "usage_us": 8_000_000},))
        self.assertIsNone(workload_util(o, effective_cpus=16, cgroup_name="ace-wl"))
        o = obs(cgroups=({"name": "ace-wl"},))
        self.assertIsNone(workload_util(o, effective_cpus=16, cgroup_name="ace-wl"))
        self.assertIsNone(
            workload_util(
                obs(cgroups=({"name": "ace-wl", "usage_us": 8_000_000},)),
                effective_cpus=None,
            )
        )
        self.assertIsNone(
            workload_util(
                obs(cgroups=({"name": "ace-wl", "usage_us": 8_000_000},)),
                effective_cpus=0,
            )
        )

    def test_multiple_cgroups_without_selector_is_ambiguous(self) -> None:
        o = obs(
            cgroups=(
                {"name": "a", "usage_us": 1_000_000},
                {"name": "b", "usage_us": 2_000_000},
            )
        )
        self.assertIsNone(workload_util(o, effective_cpus=16))
        self.assertAlmostEqual(
            workload_util(o, effective_cpus=16, cgroup_name="b"),
            2_000_000 / 16_000_000,
        )

    def test_clamps_to_one(self) -> None:
        o = obs(cgroups=({"name": "ace-wl", "usage_us": 32_000_000},))
        self.assertEqual(workload_util(o, effective_cpus=16), 1.0)

    def test_measured_window_ms_is_used_in_denominator(self) -> None:
        o = Observation(
            ts=1000,
            window_ms=1003,
            util=0.5,
            nr_running=4.0,
            runq_p99_us=1000.0,
            cgroups=({"name": "ace-wl", "usage_us": 8_024_000},),
        )
        self.assertAlmostEqual(
            workload_util(o, effective_cpus=16, cgroup_name="ace-wl"),
            0.5,
        )


class TestRouterWorkloadScope(unittest.TestCase):
    def test_disabled_by_default_uses_host_util(self) -> None:
        o = obs(util=0.05, nr=6.0, p99=500.0, cgroups=({"name": "ace-wl", "usage_us": 14_400_000},))
        router = Router(effective_cpus=16)
        self.assertEqual(router.classify(o, LoadClass.MIXED), LoadClass.IDLE)

    def test_enabled_uses_workload_util(self) -> None:
        config = RouterConfig(workload_scope=WorkloadScopeConfig(enabled=True, cgroup_name="ace-wl"))
        router = Router(config, effective_cpus=16)
        # host util 0.05 would be idle; cgroup util 0.9 with nr=6 -> throughput
        o = obs(util=0.05, nr=6.0, p99=500.0, cgroups=({"name": "ace-wl", "usage_us": 14_400_000},))
        self.assertEqual(router.classify(o, LoadClass.MIXED), LoadClass.THROUGHPUT)

    def test_enabled_missing_measurement_skips_classification(self) -> None:
        config = RouterConfig(workload_scope=WorkloadScopeConfig(enabled=True, cgroup_name="ace-wl"))
        router = Router(config, effective_cpus=16)
        o = obs(util=0.05, nr=6.0, p99=500.0, cgroups=())
        self.assertEqual(router.classify(o, LoadClass.MIXED), LoadClass.MIXED)
        self.assertEqual(router.classify(o, LoadClass.LATENCY), LoadClass.LATENCY)

    def test_idle_exit_uses_workload_util_not_host_util(self) -> None:
        config = RouterConfig(
            workload_scope=WorkloadScopeConfig(enabled=True, cgroup_name="ace-wl")
        )
        router = Router(config, effective_cpus=16)
        # 144-obs diagnostic: host util 0.093, workload util 0.146; old exit 0.20
        # trapped IDLE forever because host util never reached 0.10.
        busy = obs(
            util=0.093,
            nr=4.3,
            p99=10.0,
            cgroups=({"name": "ace-wl", "usage_us": 2_347_986},),
        )
        self.assertEqual(router.classify(busy, LoadClass.IDLE), LoadClass.MIXED)

        idle_noise = obs(
            util=0.032,
            nr=2.0,
            p99=2995.0,
            cgroups=({"name": "ace-wl", "usage_us": 1_016_837},),
        )
        self.assertEqual(router.classify(idle_noise, LoadClass.IDLE), LoadClass.IDLE)

        idle_pressure = obs(
            util=0.032,
            nr=2.0,
            p99=9000.0,
            cgroups=({"name": "ace-wl", "usage_us": 1_021_513},),
        )
        self.assertEqual(router.classify(idle_pressure, LoadClass.IDLE), LoadClass.MIXED)


class TestLoopScopeObservability(unittest.TestCase):
    CG = ({"name": "ace-wl", "weight": 100, "usage_us": 14_400_000},)

    def _read(self, path):
        import json
        return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]

    def test_scope_enabled_without_cgroups_counts_skipped_and_warns(self) -> None:
        import tempfile
        from pathlib import Path
        from agent.backend import MockBackend
        from agent.decisions import DecisionLog
        from agent.loop import AgentLoop

        observations = [
            Observation(ts=1000, util=0.05, nr_running=6.0, runq_p99_us=500.0),
            Observation(ts=2000, util=0.05, nr_running=6.0, runq_p99_us=500.0),
        ]

        class _Obs:
            def next_observation(self):
                return observations.pop(0) if observations else None

        config = RouterConfig(
            confirm_windows=1,
            min_dwell_ms=0,
            workload_scope=WorkloadScopeConfig(enabled=True, cgroup_name="ace-wl"),
        )
        with tempfile.TemporaryDirectory() as tmp:
            loop = AgentLoop(
                backend=MockBackend(switch_ms=0),
                observer=_Obs(),
                router=Router(config, current=LoadClass.MIXED, effective_cpus=16),
                log=DecisionLog(Path(tmp) / "decisions.jsonl"),
                interval_ms=0,
                echo=False,
            )
            stats = loop.run(steps=2, interval_s=0)
        self.assertEqual(stats.scope_missing_windows, 2)
        self.assertEqual(stats.decisions, 0)

    def test_decision_features_keep_cgroups_for_replay(self) -> None:
        import tempfile
        from pathlib import Path
        from agent.backend import MockBackend
        from agent.decisions import DecisionLog
        from agent.loop import AgentLoop

        observations = [
            Observation(
                ts=1000,
                util=0.05,
                nr_running=6.0,
                runq_p99_us=500.0,
                cgroups=self.CG,
            ),
        ]

        class _Obs:
            def next_observation(self):
                return observations.pop(0) if observations else None

        config = RouterConfig(
            confirm_windows=1,
            min_dwell_ms=0,
            workload_scope=WorkloadScopeConfig(enabled=True, cgroup_name="ace-wl"),
        )
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "decisions.jsonl"
            loop = AgentLoop(
                backend=MockBackend(switch_ms=0),
                observer=_Obs(),
                router=Router(config, current=LoadClass.MIXED, effective_cpus=16),
                log=DecisionLog(log_path),
                interval_ms=0,
                echo=False,
            )
            stats = loop.run(steps=1, interval_s=0)
            records = self._read(log_path)
        self.assertEqual(stats.scope_missing_windows, 0)
        self.assertEqual(stats.decisions, 1)
        self.assertEqual(records[0]["load_class_to"], "throughput")
        self.assertEqual(records[0]["features"]["cgroups"], [dict(self.CG[0])])


if __name__ == "__main__":
    unittest.main()
