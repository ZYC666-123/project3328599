# SPDX-License-Identifier: Apache-2.0
"""Skill tests: loading, conditions, templating, failure handling."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from agent.backend import MockBackend
from agent.cgroup import CgroupActionConfig, CgroupActuator
from agent.models import Observation
from agent.skills import SkillError, find_skill, load_skill, load_skills, run_skill
from agent.tools import ToolContext, default_registry

ROOT = Path(__file__).resolve().parents[1]
SKILL_DIR = ROOT / "config" / "skills"


def obs(util: float = 0.5, nr: float = 4.0, p99: float = 1000.0) -> Observation:
    return Observation(ts=1796000000000, util=util, nr_running=nr, runq_p99_us=p99)


class StubObserver:
    def __init__(self, observations: list[Observation]):
        self._items = list(observations)

    def next_observation(self) -> Observation | None:
        return self._items.pop(0) if self._items else None


def context(
    observations: list[Observation],
    backend: MockBackend | None = None,
    cgroup_actuator: CgroupActuator | None = None,
) -> ToolContext:
    return ToolContext(
        backend=backend or MockBackend(switch_ms=0),
        observer=StubObserver(observations),
        cgroup_actuator=cgroup_actuator or CgroupActuator(),
    )


def step(run, step_id: str) -> dict:
    return next(item for item in run.steps if item["id"] == step_id)


class TestLoad(unittest.TestCase):
    def test_loads_repo_skills(self) -> None:
        skills = load_skills(SKILL_DIR)
        self.assertEqual(
            sorted(skill.name for skill in skills),
            [
                "apply_cgroup_max",
                "apply_cgroup_weight",
                "handle_latency_spike",
                "handle_throughput_load",
            ],
        )

    def test_find_and_missing(self) -> None:
        self.assertEqual(find_skill("handle_latency_spike", SKILL_DIR).name, "handle_latency_spike")
        with self.assertRaises(SkillError):
            find_skill("nope", SKILL_DIR)

    def test_duplicate_step_id(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "dup.yaml"
            path.write_text(
                "name: dup\nsteps:\n"
                "  - {id: a, tool: policy.status}\n"
                "  - {id: a, tool: policy.status}\n",
                encoding="utf-8",
            )
            with self.assertRaises(SkillError):
                load_skill(path)


class TestRun(unittest.TestCase):
    def test_latency_skill_applies(self) -> None:
        skill = find_skill("handle_latency_spike", SKILL_DIR)
        backend = MockBackend(switch_ms=0)
        run = run_skill(skill, default_registry(), context([obs(util=0.4, p99=3000)], backend))
        self.assertTrue(run.ok)
        self.assertFalse(step(run, "apply")["skipped"])
        self.assertEqual(step(run, "apply")["result"]["ops"], "scx_lavd")
        self.assertEqual(backend.status().ops, "scx_lavd")
        self.assertEqual(step(run, "status")["result"]["state"], "enabled")

    def test_latency_skill_skips_when_idle(self) -> None:
        skill = find_skill("handle_latency_spike", SKILL_DIR)
        backend = MockBackend(switch_ms=0)
        run = run_skill(skill, default_registry(), context([obs(util=0.05, p99=300)], backend))
        self.assertTrue(run.ok)
        self.assertTrue(step(run, "apply")["skipped"])
        self.assertIsNone(backend.status().ops)

    def test_throughput_skill_applies(self) -> None:
        skill = find_skill("handle_throughput_load", SKILL_DIR)
        backend = MockBackend(switch_ms=0)
        run = run_skill(skill, default_registry(), context([obs(util=0.92, nr=6.0, p99=900)], backend))
        self.assertTrue(run.ok)
        self.assertEqual(backend.status().ops, "scx_rusty")

    def test_apply_failure_stops_by_default(self) -> None:
        skill = find_skill("handle_latency_spike", SKILL_DIR)
        backend = MockBackend(switch_ms=0, supported=False)
        run = run_skill(skill, default_registry(), context([obs(util=0.4, p99=3000)], backend))
        self.assertFalse(run.ok)
        self.assertFalse(step(run, "apply")["ok"])
        self.assertEqual(step(run, "apply")["error"]["code"], "E_NOT_SUPPORTED")
        self.assertEqual(len(run.steps), 4)
        self.assertNotIn("status", [item["id"] for item in run.steps])

    def test_tolerant_skill_continues(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "tolerant.yaml"
            path.write_text(
                "name: tolerant\nstop_on_error: false\nsteps:\n"
                "  - {id: apply, tool: act.apply, args: {policy: scx_lavd}}\n"
                "  - {id: status, tool: policy.status}\n",
                encoding="utf-8",
            )
            skill = load_skill(path)
            backend = MockBackend(switch_ms=0, supported=False)
            run = run_skill(skill, default_registry(), context([], backend))
            self.assertFalse(run.ok)
            self.assertEqual(len(run.steps), 2)
            self.assertEqual(step(run, "status")["result"]["state"], "disabled")

    def test_inputs_templating(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "apply_named.yaml"
            path.write_text(
                "name: apply_named\nsteps:\n"
                "  - {id: apply, tool: act.apply, args: {policy: '${inputs.policy}'}}\n"
                "  - {id: status, tool: policy.status}\n",
                encoding="utf-8",
            )
            backend = MockBackend(switch_ms=0)
            run = run_skill(
                load_skill(path),
                default_registry(),
                context([], backend),
                {"policy": "scx_rusty"},
            )
            self.assertTrue(run.ok)
            self.assertEqual(backend.status().ops, "scx_rusty")

    def test_cgroup_skill_writes_allowlisted_target(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "ace.slice").mkdir()
            (root / "ace.slice" / "cpu.weight").touch()
            actuator = CgroupActuator(
                CgroupActionConfig(
                    enabled=True,
                    root=root,
                    allowed_paths=frozenset({"ace.slice"}),
                )
            )
            skill = find_skill("apply_cgroup_weight", SKILL_DIR)
            run = run_skill(
                skill,
                default_registry(),
                context([], cgroup_actuator=actuator),
                {"path": "ace.slice", "cpu_weight": 200},
            )

            self.assertTrue(run.ok)
            self.assertEqual(
                (root / "ace.slice" / "cpu.weight").read_text(encoding="ascii"),
                "200",
            )

    def test_bad_condition_records_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad.yaml"
            path.write_text(
                "name: bad\nsteps:\n"
                "  - {id: apply, tool: act.apply, when: 'missing.path == 1', "
                "args: {policy: scx_lavd}}\n",
                encoding="utf-8",
            )
            run = run_skill(load_skill(path), default_registry(), context([]))
            self.assertFalse(run.ok)
            self.assertEqual(step(run, "apply")["error"]["code"], "E_SKILL")


if __name__ == "__main__":
    unittest.main()
