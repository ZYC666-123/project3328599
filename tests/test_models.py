# SPDX-License-Identifier: Apache-2.0
"""Strict parsing for backend status payloads."""

from __future__ import annotations

import unittest

from agent.models import Status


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
