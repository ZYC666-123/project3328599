# SPDX-License-Identifier: Apache-2.0
"""YAML skills: ordered tool calls with simple conditions and ${...} references."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .tools import ToolContext, ToolError, ToolRegistry


class SkillError(RuntimeError):
    code = "E_SKILL"

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


@dataclass(frozen=True)
class SkillStep:
    id: str
    tool: str
    args: dict = field(default_factory=dict)
    when: str | None = None


@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    steps: tuple[SkillStep, ...]
    stop_on_error: bool = True
    source: str = ""

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "description": self.description,
            "stop_on_error": self.stop_on_error,
            "steps": [
                {"id": step.id, "tool": step.tool, "args": step.args, "when": step.when}
                for step in self.steps
            ],
        }


@dataclass
class SkillRun:
    name: str
    ok: bool = True
    steps: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"name": self.name, "ok": self.ok, "steps": self.steps}


_REFERENCE = re.compile(r"\$\{([^{}]+)\}")
_CONDITION = re.compile(r"^(?P<left>.+?)\s+(?P<op>==|!=|>=|<=|>|<|in)\s+(?P<right>.+)$")


def load_skill(path: str | Path) -> Skill:
    file = Path(path)
    try:
        data = yaml.safe_load(file.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise SkillError(f"cannot load skill {file}: {exc}") from exc
    if not isinstance(data, dict):
        raise SkillError(f"skill must be a mapping: {file}")

    name = data.get("name")
    if not isinstance(name, str) or not name:
        raise SkillError(f"skill.name missing: {file}")
    raw_steps = data.get("steps")
    if not isinstance(raw_steps, list) or not raw_steps:
        raise SkillError(f"skill.steps must be a non-empty list: {file}")

    steps: list[SkillStep] = []
    seen: set[str] = set()
    for index, raw in enumerate(raw_steps, 1):
        if not isinstance(raw, dict):
            raise SkillError(f"step #{index} must be a mapping: {file}")
        tool = raw.get("tool")
        if not isinstance(tool, str) or not tool:
            raise SkillError(f"step #{index} missing tool: {file}")
        step_id = str(raw.get("id") or f"s{index}")
        if step_id in seen:
            raise SkillError(f"duplicate step id '{step_id}': {file}")
        seen.add(step_id)
        args = raw.get("args") or {}
        if not isinstance(args, dict):
            raise SkillError(f"step '{step_id}' args must be a mapping: {file}")
        when = raw.get("when")
        if when is not None and not isinstance(when, str):
            raise SkillError(f"step '{step_id}' when must be a string: {file}")
        steps.append(SkillStep(id=step_id, tool=tool, args=args, when=when))

    return Skill(
        name=name,
        description=str(data.get("description") or ""),
        steps=tuple(steps),
        stop_on_error=bool(data.get("stop_on_error", True)),
        source=str(file),
    )


def load_skills(directory: str | Path) -> list[Skill]:
    root = Path(directory)
    if not root.exists():
        return []
    return [load_skill(path) for path in sorted(root.glob("*.yaml"))]


def find_skill(name: str, directory: str | Path) -> Skill:
    for skill in load_skills(directory):
        if skill.name == name:
            return skill
    raise SkillError(f"skill not found: {name} (in {directory})")


def resolve_reference(path: str, scope: dict) -> Any:
    current: Any = scope
    for part in path.split("."):
        if isinstance(current, dict) and part in current:
            current = current[part]
        elif isinstance(current, list) and part.isdigit() and int(part) < len(current):
            current = current[int(part)]
        else:
            raise SkillError(f"unknown reference: {path}")
    return current


def resolve_args(value: Any, scope: dict) -> Any:
    if isinstance(value, str):
        match = _REFERENCE.fullmatch(value)
        if match is not None:
            return resolve_reference(match.group(1), scope)
        return _REFERENCE.sub(lambda match: str(resolve_reference(match.group(1), scope)), value)
    if isinstance(value, dict):
        return {key: resolve_args(item, scope) for key, item in value.items()}
    if isinstance(value, list):
        return [resolve_args(item, scope) for item in value]
    return value


def _operand(token: str, scope: dict) -> Any:
    token = token.strip()
    try:
        return json.loads(token)
    except json.JSONDecodeError:
        return resolve_reference(token, scope)


def _compare(expression: str, scope: dict) -> bool:
    match = _CONDITION.match(expression.strip())
    if match is None:
        return bool(_operand(expression, scope))
    left = _operand(match.group("left"), scope)
    right = _operand(match.group("right"), scope)
    op = match.group("op")
    try:
        if op == "in":
            return left in right
        if op == "==":
            return left == right
        if op == "!=":
            return left != right
        if op == ">=":
            return left >= right
        if op == "<=":
            return left <= right
        if op == ">":
            return left > right
        return left < right
    except TypeError as exc:
        raise SkillError(f"cannot compare in condition '{expression}': {exc}") from exc


def eval_condition(expression: str, scope: dict) -> bool:
    """Evaluate `a and b`, `a or b` or one comparison; no parentheses."""
    or_parts = re.split(r"\s+or\s+", expression)
    if len(or_parts) > 1:
        return any(eval_condition(part, scope) for part in or_parts)
    and_parts = re.split(r"\s+and\s+", expression)
    if len(and_parts) > 1:
        return all(eval_condition(part, scope) for part in and_parts)
    return _compare(expression, scope)


def run_skill(
    skill: Skill,
    registry: ToolRegistry,
    context: ToolContext,
    inputs: dict | None = None,
) -> SkillRun:
    scope: dict = {"inputs": dict(inputs or {}), "steps": {}}
    run = SkillRun(name=skill.name)

    for step in skill.steps:
        entry: dict = {"id": step.id, "tool": step.tool, "ok": True, "skipped": False}
        scope["steps"][step.id] = {"result": None, "ok": None, "skipped": False}
        stop = False
        try:
            if step.when is not None and not eval_condition(step.when, scope):
                entry["skipped"] = True
                scope["steps"][step.id] = {"result": None, "ok": None, "skipped": True}
            else:
                args = resolve_args(step.args, scope)
                result = registry.invoke(step.tool, args, context)
                entry["result"] = result
                scope["steps"][step.id] = {"result": result, "ok": True, "skipped": False}
                if isinstance(result, dict) and result.get("ok") is False:
                    entry["ok"] = False
                    entry["error"] = result.get("error")
                    scope["steps"][step.id] = {"result": result, "ok": False, "skipped": False}
                    run.ok = False
                    stop = skill.stop_on_error
        except (ToolError, SkillError) as exc:
            entry["ok"] = False
            entry["error"] = {"code": exc.code, "message": exc.message}
            scope["steps"][step.id] = {"result": None, "ok": False, "skipped": False}
            run.ok = False
            stop = skill.stop_on_error
        run.steps.append(entry)
        if stop:
            break

    return run
