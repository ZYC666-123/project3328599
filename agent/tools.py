# SPDX-License-Identifier: Apache-2.0
"""Standardised tool registry: JSON-Schema contracts for observe/policy/act/eval."""

from __future__ import annotations

from collections import deque
from dataclasses import asdict, dataclass, field
from typing import Any, Callable

from .backend import BackendError, SchedulerBackend
from .cgroup import CgroupActuator
from .models import Observation
from .observer import Observer

TOOL_GROUPS = ("observe", "policy", "act", "eval")


class ToolError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


def _json_type(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return type(value).__name__


def validate_json(value: Any, schema: dict, path: str = "$") -> None:
    """Validate the JSON-Schema subset used by tool contracts.

    Supported keywords: type, enum, required, properties, additionalProperties,
    items, minimum, maximum, minLength, maxLength. This keeps the openEuler
    container dependency-free (PyYAML is the only third-party package).
    """
    if not isinstance(schema, dict) or not schema:
        return

    expected = schema.get("type")
    if expected is not None:
        options = expected if isinstance(expected, list) else [expected]
        actual = _json_type(value)
        accepted = actual in options or (actual == "integer" and "number" in options)
        if not accepted:
            raise ToolError("E_PARAM", f"{path}: expected {'/'.join(options)}, got {actual}")

    if "enum" in schema:
        if not any(value == item and type(value) is type(item) for item in schema["enum"]):
            raise ToolError("E_PARAM", f"{path}: must be one of {schema['enum']}")

    if isinstance(value, dict):
        properties = schema.get("properties") or {}
        for key in schema.get("required") or []:
            if key not in value:
                raise ToolError("E_PARAM", f"{path}: missing required field '{key}'")
        additional = schema.get("additionalProperties", True)
        for key, item in value.items():
            if key in properties:
                validate_json(item, properties[key], f"{path}.{key}")
            elif additional is False:
                raise ToolError("E_PARAM", f"{path}: unexpected field '{key}'")
            elif isinstance(additional, dict):
                validate_json(item, additional, f"{path}.{key}")

    if isinstance(value, list) and isinstance(schema.get("items"), dict):
        for index, item in enumerate(value):
            validate_json(item, schema["items"], f"{path}[{index}]")

    if isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]:
            raise ToolError("E_PARAM", f"{path}: shorter than {schema['minLength']} chars")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            raise ToolError("E_PARAM", f"{path}: longer than {schema['maxLength']} chars")

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            raise ToolError("E_PARAM", f"{path}: below minimum {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            raise ToolError("E_PARAM", f"{path}: above maximum {schema['maximum']}")


@dataclass
class ToolContext:
    backend: SchedulerBackend
    observer: Observer
    cgroup_actuator: CgroupActuator = field(default_factory=CgroupActuator)
    history_limit: int = 600
    history: deque[Observation] = field(init=False)

    def __post_init__(self) -> None:
        self.history = deque(maxlen=self.history_limit)

    def observe(self) -> Observation:
        observation = self.observer.next_observation()
        if observation is None:
            raise ToolError("E_NO_DATA", "observer returned no window")
        self.history.append(observation)
        return observation


@dataclass(frozen=True)
class ToolSpec:
    name: str
    group: str
    description: str
    params_schema: dict
    returns_schema: dict
    side_effects: str
    cost: str
    reversible: bool
    handler: Callable[[dict, ToolContext], Any] = field(repr=False, compare=False)

    def __post_init__(self) -> None:
        if self.group not in TOOL_GROUPS:
            raise ValueError(f"unknown tool group: {self.group}")

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "group": self.group,
            "description": self.description,
            "params_schema": self.params_schema,
            "returns_schema": self.returns_schema,
            "side_effects": self.side_effects,
            "cost": self.cost,
            "reversible": self.reversible,
        }


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec) -> None:
        if spec.name in self._tools:
            raise ValueError(f"duplicate tool: {spec.name}")
        self._tools[spec.name] = spec

    def get(self, name: str) -> ToolSpec:
        try:
            return self._tools[name]
        except KeyError:
            raise ToolError("E_NO_TOOL", f"unknown tool: {name}") from None

    def list(self, group: str | None = None) -> list[ToolSpec]:
        if group is not None and group not in TOOL_GROUPS:
            raise ToolError("E_PARAM", f"unknown tool group: {group}")
        specs = sorted(self._tools.values(), key=lambda item: (TOOL_GROUPS.index(item.group), item.name))
        return [spec for spec in specs if group is None or spec.group == group]

    def invoke(self, name: str, args: dict | None, context: ToolContext) -> Any:
        spec = self.get(name)
        args = {} if args is None else args
        if not isinstance(args, dict):
            raise ToolError("E_PARAM", f"{name}.args: expected object")
        validate_json(args, spec.params_schema, f"{name}.args")
        try:
            result = spec.handler(args, context)
        except BackendError as exc:
            raise ToolError(exc.code.value, exc.message) from exc
        validate_json(result, spec.returns_schema, f"{name}.returns")
        return result


# --- built-in tool handlers -------------------------------------------------

_EMPTY_ARGS = {"type": "object", "properties": {}, "additionalProperties": False}


def _observe_window(args: dict, context: ToolContext) -> dict:
    return context.observe().to_dict(include_cgroups=True)


def _policy_list(args: dict, context: ToolContext) -> list[dict]:
    return [policy.to_dict() for policy in context.backend.list_policies()]


def _policy_status(args: dict, context: ToolContext) -> dict:
    return asdict(context.backend.status())


def _policy_has(args: dict, context: ToolContext) -> dict:
    name = args["policy"]
    available = any(policy.name == name for policy in context.backend.list_policies())
    return {"policy": name, "available": available}


def _act_apply(args: dict, context: ToolContext) -> dict:
    result = context.backend.apply(args["policy"], args.get("params") or {})
    return asdict(result)


def _act_unload(args: dict, context: ToolContext) -> dict:
    context.backend.unload()
    status = context.backend.status()
    return {"ok": True, "state": status.state}


def _act_cgroup(args: dict, context: ToolContext) -> dict:
    return context.cgroup_actuator.apply(
        args["path"],
        cpu_weight=args.get("cpu_weight"),
        cpu_max=args.get("cpu_max"),
    )


def _mean(values: list[float]) -> float:
    return round(sum(values) / len(values), 3) if values else 0.0


def _window_stats(args: dict, context: ToolContext) -> dict:
    window = int(args.get("window", 10))
    samples = list(context.history)[-window:]
    if not samples:
        raise ToolError("E_NO_DATA", "history is empty; call observe.window first")
    return {
        "count": len(samples),
        "util": {
            "mean": _mean([item.util for item in samples]),
            "max": round(max(item.util for item in samples), 3),
        },
        "nr_running": {
            "mean": _mean([item.nr_running for item in samples]),
            "max": round(max(item.nr_running for item in samples), 3),
        },
        "runq_p99_us": {
            "mean": _mean([item.runq_p99_us for item in samples]),
            "max": round(max(item.runq_p99_us for item in samples), 1),
            "min": round(min(item.runq_p99_us for item in samples), 1),
        },
    }


def _compare_windows(args: dict, context: ToolContext) -> dict:
    window = int(args.get("window", 5))
    needed = window * 2
    samples = list(context.history)
    if len(samples) < needed:
        raise ToolError(
            "E_NOT_ENOUGH_DATA",
            f"need {needed} observations, have {len(samples)}",
        )
    pre = samples[-needed:-window]
    post = samples[-window:]

    def means(items: list[Observation]) -> dict:
        return {
            "util": _mean([item.util for item in items]),
            "nr_running": _mean([item.nr_running for item in items]),
            "runq_p99_us": _mean([item.runq_p99_us for item in items]),
        }

    pre_means = means(pre)
    post_means = means(post)
    return {
        "window": window,
        "pre": pre_means,
        "post": post_means,
        "delta": {key: round(post_means[key] - pre_means[key], 3) for key in pre_means},
    }


_OBSERVATION_KEYS = ("ts", "util", "nr_running", "runq_p99_us")

_BUILTIN_SPECS = (
    ToolSpec(
        name="observe.window",
        group="observe",
        description="从 observer 取一个 1 Hz 观测窗口，并写入内存历史",
        params_schema=_EMPTY_ARGS,
        returns_schema={
            "type": "object",
            "required": list(_OBSERVATION_KEYS),
            "properties": {
                "ts": {"type": "integer"},
                "util": {"type": "number"},
                "nr_running": {"type": "number"},
                "runq_p99_us": {"type": "number"},
                "cgroups": {"type": "array"},
            },
        },
        side_effects="none",
        cost="~1 window",
        reversible=True,
        handler=_observe_window,
    ),
    ToolSpec(
        name="policy.list",
        group="policy",
        description="列出 policy_service 当前可用的调度策略",
        params_schema=_EMPTY_ARGS,
        returns_schema={
            "type": "array",
            "items": {
                "type": "object",
                "required": ["name", "version", "switch_cost_ms"],
                "properties": {
                    "name": {"type": "string"},
                    "version": {"type": "string"},
                    "switch_cost_ms": {"type": "integer"},
                },
            },
        },
        side_effects="none",
        cost="~1 ms",
        reversible=True,
        handler=_policy_list,
    ),
    ToolSpec(
        name="policy.status",
        group="policy",
        description="查询 sched_ext 当前状态、ops 名与 watchdog fallback 标志",
        params_schema=_EMPTY_ARGS,
        returns_schema={
            "type": "object",
            "required": ["state", "ops", "uptime_ms", "fallback"],
            "properties": {
                "state": {"type": "string", "enum": ["disabled", "enabling", "enabled", "disabling"]},
                "ops": {"type": ["string", "null"]},
                "uptime_ms": {"type": "integer", "minimum": 0},
                "fallback": {"type": "boolean"},
            },
        },
        side_effects="none",
        cost="~1 ms",
        reversible=True,
        handler=_policy_status,
    ),
    ToolSpec(
        name="policy.has",
        group="policy",
        description="检查某个策略名是否在当前 policy_service 的可用列表中",
        params_schema={
            "type": "object",
            "required": ["policy"],
            "properties": {"policy": {"type": "string", "minLength": 1}},
            "additionalProperties": False,
        },
        returns_schema={
            "type": "object",
            "required": ["policy", "available"],
            "properties": {"policy": {"type": "string"}, "available": {"type": "boolean"}},
        },
        side_effects="none",
        cost="~1 ms",
        reversible=True,
        handler=_policy_has,
    ),
    ToolSpec(
        name="act.apply",
        group="act",
        description="热切换到一个 scx 策略；相同参数重复调用由后端保证幂等",
        params_schema={
            "type": "object",
            "required": ["policy"],
            "properties": {
                "policy": {"type": "string", "minLength": 1},
                "params": {"type": "object"},
            },
            "additionalProperties": False,
        },
        returns_schema={
            "type": "object",
            "required": ["ok"],
            "properties": {
                "ok": {"type": "boolean"},
                "ops": {"type": ["string", "null"]},
                "switch_ms": {"type": ["integer", "null"]},
                "state": {"type": ["string", "null"]},
                "error": {"type": ["object", "null"]},
            },
        },
        side_effects="切换宿主机 sched_ext 策略，影响全局调度",
        cost="100-800 ms",
        reversible=True,
        handler=_act_apply,
    ),
    ToolSpec(
        name="act.cgroup",
        group="act",
        description="向 profile 允许的已有 cgroup 写入 cpu.weight/cpu.max；不创建或迁移 cgroup",
        params_schema={
            "type": "object",
            "required": ["path"],
            "properties": {
                "path": {"type": "string", "minLength": 1},
                "cpu_weight": {"type": "integer", "minimum": 1, "maximum": 10000},
                "cpu_max": {"type": "string", "minLength": 1},
            },
            "additionalProperties": False,
        },
        returns_schema={
            "type": "object",
            "required": ["ok", "applied", "path"],
            "properties": {
                "ok": {"type": "boolean"},
                "applied": {"type": "boolean"},
                "path": {"type": "string"},
                "writes": {
                    "type": "object",
                    "additionalProperties": {"type": "string"},
                },
                "reason": {"type": "string"},
                "error": {"type": "string"},
            },
        },
        side_effects="写入已有 cgroup 的 cpu.weight/cpu.max，影响该 cgroup 的 CPU 配额",
        cost="~1 ms",
        reversible=False,
        handler=_act_cgroup,
    ),
    ToolSpec(
        name="act.unload",
        group="act",
        description="卸载当前 scx 策略，回到内核默认调度器",
        params_schema=_EMPTY_ARGS,
        returns_schema={
            "type": "object",
            "required": ["ok", "state"],
            "properties": {"ok": {"type": "boolean"}, "state": {"type": "string"}},
        },
        side_effects="卸载宿主机 sched_ext 策略",
        cost="100-800 ms",
        reversible=True,
        handler=_act_unload,
    ),
    ToolSpec(
        name="eval.window_stats",
        group="eval",
        description="对最近 N 个观测窗口做均值/极值统计",
        params_schema={
            "type": "object",
            "properties": {"window": {"type": "integer", "minimum": 1, "maximum": 600}},
            "additionalProperties": False,
        },
        returns_schema={
            "type": "object",
            "required": ["count", "util", "nr_running", "runq_p99_us"],
        },
        side_effects="none",
        cost="~1 ms",
        reversible=True,
        handler=_window_stats,
    ),
    ToolSpec(
        name="eval.compare",
        group="eval",
        description="比较切换前后各 N 个窗口的均值差（供验效/回滚使用）",
        params_schema={
            "type": "object",
            "properties": {"window": {"type": "integer", "minimum": 1, "maximum": 300}},
            "additionalProperties": False,
        },
        returns_schema={
            "type": "object",
            "required": ["window", "pre", "post", "delta"],
        },
        side_effects="none",
        cost="~1 ms",
        reversible=True,
        handler=_compare_windows,
    ),
)


def default_registry() -> ToolRegistry:
    registry = ToolRegistry()
    for spec in _BUILTIN_SPECS:
        registry.register(spec)
    return registry
