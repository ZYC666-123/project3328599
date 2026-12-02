# SPDX-License-Identifier: Apache-2.0
"""Cgroup v2 degradation controller and profile wiring."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from agent.cgroup import CgroupConfig, CgroupDegradation, NoopDegradation
from agent.profile import degradation_from_profile


class TestNoopDegradation(unittest.TestCase):
    def test_disabled_profile_uses_noop(self) -> None:
        controller = degradation_from_profile({})
        self.assertIsInstance(controller, NoopDegradation)
        result = controller.apply()
        self.assertTrue(result["ok"])
        self.assertFalse(result["applied"])
        self.assertEqual(result["reason"], "disabled")


class TestCgroupConfig(unittest.TestCase):
    def test_defaults(self) -> None:
        config = CgroupConfig.from_dict(None)
        self.assertFalse(config.enabled)
        self.assertEqual(config.path, "ace.slice")
        self.assertIsNone(config.cpu_weight)
        self.assertIsNone(config.cpu_max)

    def test_enabled_profile_builds_cgroup_controller(self) -> None:
        controller = degradation_from_profile(
            {
                "degradation": {
                    "enabled": True,
                    "path": "ace.slice",
                    "cpu_weight": 50,
                    "cpu_max": "25000 100000",
                }
            }
        )
        self.assertIsInstance(controller, CgroupDegradation)
        self.assertEqual(controller.config.cpu_weight, 50)


class TestCgroupDegradation(unittest.TestCase):
    def test_writes_configured_controls(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "ace.slice").mkdir()
            controller = CgroupDegradation(
                CgroupConfig(
                    enabled=True,
                    path="ace.slice",
                    cpu_weight=100,
                    cpu_max="50000 100000",
                ),
                root=root,
            )

            result = controller.apply()

            self.assertTrue(result["ok"], result)
            self.assertTrue(result["applied"])
            self.assertEqual(
                (root / "ace.slice" / "cpu.weight").read_text(encoding="ascii"),
                "100",
            )
            self.assertEqual(
                (root / "ace.slice" / "cpu.max").read_text(encoding="ascii"),
                "50000 100000",
            )

    def test_accepts_absolute_path_under_root(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "ace.slice").mkdir()
            controller = CgroupDegradation(
                CgroupConfig(
                    enabled=True,
                    path=str(root / "ace.slice"),
                    cpu_weight=100,
                ),
                root=root,
            )

            result = controller.apply()

            self.assertTrue(result["ok"], result)
            self.assertEqual(
                (root / "ace.slice" / "cpu.weight").read_text(encoding="ascii"),
                "100",
            )

    def test_missing_target_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            controller = CgroupDegradation(
                CgroupConfig(enabled=True, path="ace.slice", cpu_weight=100),
                root=Path(tmp),
            )

            result = controller.apply()

            self.assertFalse(result["ok"])
            self.assertFalse(result["applied"])
            self.assertIn("not found", result["error"])

    def test_rejects_paths_outside_root(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "ace.slice").mkdir()
            for path in ("../escape", "/etc"):
                with self.subTest(path=path):
                    controller = CgroupDegradation(
                        CgroupConfig(enabled=True, path=path, cpu_weight=100),
                        root=root,
                    )
                    result = controller.apply()
                    self.assertFalse(result["ok"])
                    self.assertFalse(result["applied"])
                    self.assertIn("path", result["error"])

    def test_rejects_invalid_controls(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "ace.slice").mkdir()
            cases = [
                CgroupConfig(enabled=True, path="ace.slice", cpu_weight=0),
                CgroupConfig(enabled=True, path="ace.slice", cpu_weight=10001),
                CgroupConfig(enabled=True, path="ace.slice", cpu_max="100"),
                CgroupConfig(enabled=True, path="ace.slice", cpu_max="0 100000"),
                CgroupConfig(enabled=True, path="ace.slice", cpu_max="100 0"),
                CgroupConfig(enabled=True, path="ace.slice"),
            ]
            for config in cases:
                with self.subTest(config=config):
                    result = CgroupDegradation(config, root=root).apply()
                    self.assertFalse(result["ok"])
                    self.assertFalse(result["applied"])
                    self.assertFalse((root / "ace.slice" / "cpu.weight").exists())
                    self.assertFalse((root / "ace.slice" / "cpu.max").exists())


if __name__ == "__main__":
    unittest.main()
