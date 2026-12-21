# SPDX-License-Identifier: Apache-2.0
"""Cgroup v2 degradation controller and profile wiring."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from agent.cgroup import (
    CgroupActionConfig,
    CgroupActuator,
    CgroupConfig,
    CgroupDegradation,
    NoopDegradation,
)
from agent.profile import degradation_from_profile, resource_control_from_profile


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
        assert isinstance(controller, CgroupDegradation)
        self.assertEqual(controller.config.cpu_weight, 50)


class TestCgroupDegradation(unittest.TestCase):
    def test_writes_configured_controls(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "ace.slice").mkdir()
            (root / "ace.slice" / "cpu.weight").touch()
            (root / "ace.slice" / "cpu.max").touch()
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
            (root / "ace.slice" / "cpu.weight").touch()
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


class TestCgroupActuator(unittest.TestCase):
    def test_disabled_does_not_touch_disk(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "ace.slice").mkdir()
            actuator = CgroupActuator(
                CgroupActionConfig(enabled=False, root=root, allowed_paths=frozenset({"ace.slice"}))
            )

            result = actuator.apply("ace.slice", cpu_weight=100)

            self.assertTrue(result["ok"])
            self.assertFalse(result["applied"])
            self.assertEqual(result["reason"], "disabled")
            self.assertFalse((root / "ace.slice" / "cpu.weight").exists())

    def test_writes_only_allowlisted_existing_cgroup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "ace.slice").mkdir()
            (root / "ace.slice" / "cpu.weight").touch()
            (root / "ace.slice" / "cpu.max").touch()
            actuator = CgroupActuator(
                CgroupActionConfig(enabled=True, root=root, allowed_paths=frozenset({"ace.slice"}))
            )

            result = actuator.apply("ace.slice", cpu_weight=200, cpu_max="50000 100000")

            self.assertTrue(result["ok"], result)
            self.assertTrue(result["applied"])
            self.assertEqual(
                (root / "ace.slice" / "cpu.weight").read_text(encoding="ascii"),
                "200",
            )
            self.assertEqual(
                (root / "ace.slice" / "cpu.max").read_text(encoding="ascii"),
                "50000 100000",
            )

    def test_rejects_missing_control_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "ace.slice").mkdir()
            actuator = CgroupActuator(
                CgroupActionConfig(enabled=True, root=root, allowed_paths=frozenset({"ace.slice"}))
            )

            result = actuator.apply("ace.slice", cpu_weight=200)

            self.assertFalse(result["ok"])
            self.assertIn("cpu.weight", result["error"])
            self.assertFalse((root / "ace.slice" / "cpu.weight").exists())

    def test_rejects_path_not_in_allowlist(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "ace.slice").mkdir()
            (root / "other.slice").mkdir()
            actuator = CgroupActuator(
                CgroupActionConfig(enabled=True, root=root, allowed_paths=frozenset({"ace.slice"}))
            )

            result = actuator.apply("other.slice", cpu_weight=100)

            self.assertFalse(result["ok"])
            self.assertIn("allowed_paths", result["error"])
            self.assertFalse((root / "other.slice" / "cpu.weight").exists())

    def test_rejects_empty_allowlist(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "ace.slice").mkdir()
            actuator = CgroupActuator(CgroupActionConfig(enabled=True, root=root))

            result = actuator.apply("ace.slice", cpu_weight=100)

            self.assertFalse(result["ok"])
            self.assertIn("allowed_paths", result["error"])

    def test_missing_target_and_escape_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "ace.slice").mkdir()
            actuator = CgroupActuator(
                CgroupActionConfig(
                    enabled=True,
                    root=root,
                    allowed_paths=frozenset({"ace.slice", "missing.slice"}),
                )
            )

            missing = actuator.apply("missing.slice", cpu_weight=100)
            escape = actuator.apply("../escape", cpu_weight=100)

            self.assertFalse(missing["ok"])
            self.assertIn("not found", missing["error"])
            self.assertFalse(escape["ok"])
            self.assertIn("path", escape["error"])

    def test_rejects_invalid_control_values(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "ace.slice").mkdir()
            actuator = CgroupActuator(
                CgroupActionConfig(enabled=True, root=root, allowed_paths=frozenset({"ace.slice"}))
            )

            cases: tuple[tuple[int | None, str | None], ...] = (
                (0, None),
                (10001, None),
                (None, "100"),
                (None, "0 100000"),
                (None, None),
            )
            for cpu_weight, cpu_max in cases:
                with self.subTest(cpu_weight=cpu_weight, cpu_max=cpu_max):
                    result = actuator.apply(
                        "ace.slice", cpu_weight=cpu_weight, cpu_max=cpu_max
                    )
                    self.assertFalse(result["ok"])
                    self.assertFalse(result["applied"])
            self.assertFalse((root / "ace.slice" / "cpu.weight").exists())
            self.assertFalse((root / "ace.slice" / "cpu.max").exists())

    def test_accepts_absolute_allowlisted_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "ace.slice"
            target.mkdir()
            (target / "cpu.weight").touch()
            actuator = CgroupActuator(
                CgroupActionConfig(
                    enabled=True,
                    root=root,
                    allowed_paths=frozenset({str(target)}),
                )
            )

            result = actuator.apply(str(target), cpu_weight=100)

            self.assertTrue(result["ok"], result)
            self.assertEqual((target / "cpu.weight").read_text(encoding="ascii"), "100")

    def test_partial_write_reports_what_was_applied(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "ace.slice"
            target.mkdir()
            (target / "cpu.weight").touch()
            (target / "cpu.max").mkdir()
            actuator = CgroupActuator(
                CgroupActionConfig(
                    enabled=True,
                    root=root,
                    allowed_paths=frozenset({"ace.slice"}),
                )
            )

            result = actuator.apply(
                "ace.slice", cpu_weight=200, cpu_max="50000 100000"
            )

            self.assertFalse(result["ok"])
            self.assertTrue(result["applied"])
            self.assertEqual(result["writes"], {"cpu.weight": "200"})
            self.assertIn("cpu.max", result["error"])

    def test_symlink_escape_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / "root"
            outside = base / "outside"
            root.mkdir()
            outside.mkdir()
            (outside / "cpu.weight").touch()
            (root / "ace.slice").symlink_to(outside, target_is_directory=True)
            actuator = CgroupActuator(
                CgroupActionConfig(
                    enabled=True,
                    root=root,
                    allowed_paths=frozenset({"ace.slice"}),
                )
            )

            result = actuator.apply("ace.slice", cpu_weight=100)

            self.assertFalse(result["ok"])
            self.assertFalse(result["applied"])
            self.assertIn("escapes", result["error"])
            self.assertEqual(
                (outside / "cpu.weight").read_text(encoding="ascii"), ""
            )

    def test_root_directory_target_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            actuator = CgroupActuator(
                CgroupActionConfig(
                    enabled=True,
                    root=root,
                    allowed_paths=frozenset({"."}),
                )
            )

            result = actuator.apply(".", cpu_weight=100)

            self.assertFalse(result["ok"])
            self.assertFalse(result["applied"])
            self.assertIn("path", result["error"])

    def test_profile_wiring_defaults_to_disabled(self) -> None:
        actuator = resource_control_from_profile({})
        self.assertFalse(actuator.enabled)
        self.assertEqual(actuator.apply("ace.slice", cpu_weight=100)["reason"], "disabled")

        enabled = resource_control_from_profile(
            {
                "resource_control": {
                    "enabled": True,
                    "root": "/tmp/ace-cgroup",
                    "allowed_paths": ["ace.slice"],
                }
            }
        )
        self.assertTrue(enabled.enabled)
        self.assertEqual(enabled.config.allowed_paths, frozenset({"ace.slice"}))


if __name__ == "__main__":
    unittest.main()
