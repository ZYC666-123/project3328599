# SPDX-License-Identifier: Apache-2.0
"""Tool registry tests: schema validation, built-in tools, contracts."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from agent.backend import MockBackend
from agent.cgroup import CgroupActionConfig, CgroupActuator
from agent.models import Observation
from agent.tools import ToolContext, ToolError, default_registry, validate_json


def obs(ts: int, util: float = 0.5, nr: float = 4.0, p99: float = 1000.0) -> Observation:
    return Observation(ts=ts, util=util, nr_running=nr, runq_p99_us=p99)


class StubObserver:
    def __init__(self, observations: list[Observation]):
        self._items = list(observations)
        self._index = 0

    def next_observation(self) -> Observation | None:
        if self._index >= len(self._items):
            return None
        item = self._items[self._index]
        self._index += 1
        return item


class TestValidateJson(unittest.TestCase):
    def test_required_and_types(self) -> None:
        schema = {
            "type": "object",
            "required": ["policy"],
            "properties": {"policy": {"type": "string", "minLength": 1}},
            "additionalProperties": False,
        }
        validate_json({"policy": "scx_lavd"}, schema)
        with self.assertRaises(ToolError):
            validate_json({}, schema)
        with self.assertRaises(ToolError):
            validate_json({"policy": ""}, schema)
        with self.assertRaises(ToolError):
            validate_json({"policy": "x", "extra": 1}, schema)

    def test_enum_and_number(self) -> None:
        schema = {"type": "integer", "enum": [1, 2, 3]}
        validate_json(2, schema)
        with self.assertRaises(ToolError):
            validate_json(4, schema)
        with self.assertRaises(ToolError):
            validate_json(True, schema)
        validate_json(2, {"type": "number", "minimum": 1, "maximum": 3})
        with self.assertRaises(ToolError):
            validate_json(0.5, {"type": "number", "minimum": 1})


class TestRegistry(unittest.TestCase):
    def setUp(self) -> None:
        self.registry = default_registry()
        self.context = ToolContext(backend=MockBackend(switch_ms=0), observer=StubObserver([]))

    def test_builtin_groups(self) -> None:
        names = [spec.name for spec in self.registry.list()]
        self.assertEqual(len(names), 9)
        self.assertEqual(
            [spec.name for spec in self.registry.list("act")],
            ["act.apply", "act.cgroup", "act.unload"],
        )
        self.assertNotIn("handler", self.registry.get("act.apply").to_dict())

    def test_unknown_tool(self) -> None:
        with self.assertRaises(ToolError) as raised:
            self.registry.get("nope")
        self.assertEqual(raised.exception.code, "E_NO_TOOL")

    def test_apply_validates_args(self) -> None:
        with self.assertRaises(ToolError) as raised:
            self.registry.invoke("act.apply", {}, self.context)
        self.assertEqual(raised.exception.code, "E_PARAM")
        with self.assertRaises(ToolError):
            self.registry.invoke("act.apply", {"policy": "scx_lavd", "extra": True}, self.context)

    def test_apply_and_status(self) -> None:
        result = self.registry.invoke("act.apply", {"policy": "scx_lavd"}, self.context)
        self.assertTrue(result["ok"])
        status = self.registry.invoke("policy.status", {}, self.context)
        self.assertEqual(status["ops"], "scx_lavd")
        self.assertEqual(status["state"], "enabled")
        unloaded = self.registry.invoke("act.unload", {}, self.context)
        self.assertTrue(unloaded["ok"])
        self.assertEqual(unloaded["state"], "disabled")

    def test_policy_list(self) -> None:
        policies = self.registry.invoke("policy.list", {}, self.context)
        self.assertIn("scx_lavd", [item["name"] for item in policies])

    def test_policy_has(self) -> None:
        self.assertTrue(
            self.registry.invoke("policy.has", {"policy": "scx_lavd"}, self.context)["available"]
        )
        self.assertFalse(
            self.registry.invoke("policy.has", {"policy": "nope"}, self.context)["available"]
        )


class TestCgroupTool(unittest.TestCase):
    def setUp(self) -> None:
        self.registry = default_registry()

    def test_disabled_by_default(self) -> None:
        context = ToolContext(backend=MockBackend(), observer=StubObserver([]))
        result = self.registry.invoke(
            "act.cgroup",
            {"path": "ace.slice", "cpu_weight": 100},
            context,
        )
        self.assertTrue(result["ok"])
        self.assertFalse(result["applied"])
        self.assertEqual(result["reason"], "disabled")

    def test_validates_arguments(self) -> None:
        context = ToolContext(backend=MockBackend(), observer=StubObserver([]))
        with self.assertRaises(ToolError) as raised:
            self.registry.invoke("act.cgroup", {}, context)
        self.assertEqual(raised.exception.code, "E_PARAM")
        with self.assertRaises(ToolError):
            self.registry.invoke(
                "act.cgroup",
                {"path": "ace.slice", "cpu_weight": "200"},
                context,
            )

    def test_writes_through_enabled_actuator(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "ace.slice").mkdir()
            (root / "ace.slice" / "cpu.weight").touch()
            context = ToolContext(
                backend=MockBackend(),
                observer=StubObserver([]),
                cgroup_actuator=CgroupActuator(
                    CgroupActionConfig(
                        enabled=True,
                        root=root,
                        allowed_paths=frozenset({"ace.slice"}),
                    )
                ),
            )

            result = self.registry.invoke(
                "act.cgroup",
                {"path": "ace.slice", "cpu_weight": 150},
                context,
            )

            self.assertTrue(result["ok"], result)
            self.assertTrue(result["applied"])
            self.assertEqual(
                (root / "ace.slice" / "cpu.weight").read_text(encoding="ascii"),
                "150",
            )


class TestEvalTools(unittest.TestCase):
    def setUp(self) -> None:
        self.observer = StubObserver(
            [obs(1000, util=0.1, p99=100), obs(2000, util=0.2, p99=200),
             obs(3000, util=0.3, p99=300), obs(4000, util=0.4, p99=400)]
        )
        self.registry = default_registry()
        self.context = ToolContext(backend=MockBackend(), observer=self.observer)

    def test_observe_and_stats(self) -> None:
        with self.assertRaises(ToolError) as raised:
            self.registry.invoke("eval.window_stats", {}, self.context)
        self.assertEqual(raised.exception.code, "E_NO_DATA")

        for _ in range(4):
            self.registry.invoke("observe.window", {}, self.context)
        stats = self.registry.invoke("eval.window_stats", {"window": 2}, self.context)
        self.assertEqual(stats["count"], 2)
        self.assertEqual(stats["util"]["mean"], 0.35)
        self.assertEqual(stats["runq_p99_us"]["max"], 400.0)

        compare = self.registry.invoke("eval.compare", {"window": 2}, self.context)
        self.assertEqual(compare["pre"]["util"], 0.15)
        self.assertEqual(compare["post"]["util"], 0.35)
        self.assertEqual(compare["delta"]["util"], 0.2)

    def test_compare_needs_enough_history(self) -> None:
        self.registry.invoke("observe.window", {}, self.context)
        with self.assertRaises(ToolError) as raised:
            self.registry.invoke("eval.compare", {"window": 2}, self.context)
        self.assertEqual(raised.exception.code, "E_NOT_ENOUGH_DATA")


if __name__ == "__main__":
    unittest.main()
