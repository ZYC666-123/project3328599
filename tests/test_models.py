# SPDX-License-Identifier: Apache-2.0
"""Strict parsing for backend status payloads."""

from __future__ import annotations

import unittest

from agent.models import Status


from agent.models import Observation, Status


class TestObservationRunqSamples(unittest.TestCase):
    def test_missing_runq_samples_defaults_to_none(self) -> None:
        obs = Observation.from_dict(
            {
                "ts": 1,
                "window_ms": 1000,
                "util": 0.5,
                "nr_running": 2.0,
                "runq_p99_us": 800.0,
                "wakeup_rate": 100.0,
                "ctx_switch_rate": 200.0,
                "psi_cpu_some": 0.1,
                "psi_io_some": 0.0,
            }
        )
        self.assertIsNone(obs.runq_samples)

    def test_runq_samples_present_is_parsed(self) -> None:
        obs = Observation.from_dict(
            {
                "ts": 1,
                "window_ms": 1000,
                "util": 0.5,
                "nr_running": 2.0,
                "runq_p99_us": 800.0,
                "runq_samples": 240,
                "wakeup_rate": 100.0,
                "ctx_switch_rate": 200.0,
                "psi_cpu_some": 0.1,
                "psi_io_some": 0.0,
            }
        )
        self.assertEqual(obs.runq_samples, 240)
        self.assertEqual(obs.to_dict()["runq_samples"], 240)

    def test_runq_samples_omitted_from_dict_when_none(self) -> None:
        obs = Observation(
            ts=1,
            util=0.5,
            nr_running=2.0,
            runq_p99_us=800.0,
            wakeup_rate=100.0,
            ctx_switch_rate=200.0,
            psi_cpu_some=0.1,
            psi_io_some=0.0,
        )
        self.assertNotIn("runq_samples", obs.to_dict())

    def test_runq_samples_rejects_invalid(self) -> None:
        with self.assertRaises(ValueError):
            Observation(ts=1, util=0.5, runq_samples=-1)
        with self.assertRaises(ValueError):
            Observation(ts=1, util=0.5, runq_samples=1.5)


class TestObservationV08Fields(unittest.TestCase):
    def _base(self) -> dict:
        return {
            "ts": 1,
            "window_ms": 1000,
            "util": 0.5,
            "nr_running": 2.0,
            "runq_p99_us": 800.0,
            "wakeup_rate": 100.0,
            "ctx_switch_rate": 200.0,
            "psi_cpu_some": 0.1,
            "psi_io_some": 0.0,
        }

    def test_new_fields_roundtrip(self) -> None:
        data = self._base()
        data.update(
            psi_cpu_available=True,
            psi_io_available=False,
            cpuset_count=16,
            cpu_util_max=0.94,
            cpu_util_p95=0.83,
            busy_cpu_count=3,
        )
        obs = Observation.from_dict(data)
        self.assertTrue(obs.psi_cpu_available)
        self.assertFalse(obs.psi_io_available)
        self.assertEqual(obs.cpuset_count, 16)
        self.assertAlmostEqual(obs.cpu_util_max, 0.94)
        self.assertAlmostEqual(obs.cpu_util_p95, 0.83)
        self.assertEqual(obs.busy_cpu_count, 3)
        out = obs.to_dict()
        self.assertTrue(out["psi_cpu_available"])
        self.assertFalse(out["psi_io_available"])
        self.assertEqual(out["cpuset_count"], 16)
        self.assertEqual(out["busy_cpu_count"], 3)

    def test_new_fields_absent_default_to_none_and_omitted(self) -> None:
        obs = Observation.from_dict(self._base())
        for name in (
            "psi_cpu_available",
            "psi_io_available",
            "cpuset_count",
            "cpu_util_max",
            "cpu_util_p95",
            "busy_cpu_count",
        ):
            self.assertIsNone(getattr(obs, name))
        out = obs.to_dict()
        for name in (
            "psi_cpu_available",
            "psi_io_available",
            "cpuset_count",
            "cpu_util_max",
            "cpu_util_p95",
            "busy_cpu_count",
        ):
            self.assertNotIn(name, out)

    def test_new_fields_reject_invalid(self) -> None:
        with self.assertRaises(ValueError):
            Observation(ts=1, util=0.5, psi_cpu_available=1)
        with self.assertRaises(ValueError):
            Observation(ts=1, util=0.5, psi_io_available="yes")
        with self.assertRaises(ValueError):
            Observation(ts=1, util=0.5, cpuset_count=0)
        with self.assertRaises(ValueError):
            Observation(ts=1, util=0.5, cpu_util_max=1.5)
        with self.assertRaises(ValueError):
            Observation(ts=1, util=0.5, cpu_util_max=float("nan"))
        with self.assertRaises(ValueError):
            Observation(ts=1, util=0.5, busy_cpu_count=-1)


class TestStatusFromDict(unittest.TestCase):
    def test_valid_payload(self) -> None:
        status = Status.from_dict(
            {
                "state": "enabled",
                "ops": "scx_rusty",
                "uptime_ms": 12,
                "fallback": False,
            }
        )
        self.assertEqual(status.state, "enabled")
        self.assertEqual(status.ops, "scx_rusty")
        self.assertEqual(status.uptime_ms, 12)
        self.assertFalse(status.fallback)

    def test_fallback_string_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            Status.from_dict({"state": "enabled", "fallback": "false"})

    def test_fallback_integer_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            Status.from_dict({"state": "enabled", "fallback": 0})

    def test_state_type_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            Status.from_dict({"state": 1})

    def test_state_enum_is_enforced(self) -> None:
        with self.assertRaises(ValueError):
            Status.from_dict({"state": "paused"})

    def test_ops_type_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            Status.from_dict({"state": "enabled", "ops": 1})

    def test_uptime_type_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            Status.from_dict({"state": "enabled", "uptime_ms": "12"})
        with self.assertRaises(ValueError):
            Status.from_dict({"state": "enabled", "uptime_ms": -1})


if __name__ == "__main__":
    unittest.main()
