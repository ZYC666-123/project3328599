# SPDX-License-Identifier: Apache-2.0
"""Load classification and policy routing with hysteresis and minimum dwell."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Iterable

from .learning import ContextualBandit, LearningConfig
from .models import DEFAULT_POLICY, Observation
from .scope import WorkloadScopeConfig, workload_util


class LoadClass(str, Enum):
    IDLE = "idle"
    LATENCY = "latency"
    THROUGHPUT = "throughput"
    MIXED = "mixed"


_DEFAULT_POLICY_MAP = {
    "latency": "scx_lavd",
    "throughput": "scx_rusty",
    "mixed": "scx_bpfland",
    "idle": "scx_simple",
}


@dataclass
class RouterConfig:
    min_dwell_ms: int = 2500
    confirm_windows: int = 2
    throughput_min_running: float = 3.0
    latency_max_util: float = 0.80
    latency_enter_us: float = 2500.0
    latency_exit_us: float = 1500.0
    throughput_enter_util: float = 0.85
    throughput_exit_util: float = 0.75
    idle_enter_util: float = 0.10
    idle_exit_util: float = 0.12
    idle_exit_runq_us: float = 4000.0
    # 低 util 高唤醒率即“延迟敏感负载”（HTTP 请求、Redis 突发）的最小唤醒率门槛。
    # wakeup_rate 与调度器无关，而 runq_p99_us 会被当前调度器抬高，故延迟信号必须在
    # IDLE 判定之前检查，避免低 util 延迟负载被当前低 runq 误判为 IDLE。
    latency_wakeup_min: float = 3000.0
    policy_map: dict[str, str] = field(default_factory=lambda: dict(_DEFAULT_POLICY_MAP))
    learning: LearningConfig = field(default_factory=LearningConfig)
    workload_scope: WorkloadScopeConfig = field(default_factory=WorkloadScopeConfig)

    def __post_init__(self) -> None:
        missing = sorted(set(_DEFAULT_POLICY_MAP) - set(self.policy_map))
        if missing:
            raise ValueError(
                "policy_map missing load classes: " + ", ".join(missing)
            )
        invalid = [
            name
            for name, policy in self.policy_map.items()
            if not isinstance(policy, str) or not policy.strip()
        ]
        if invalid:
            raise ValueError(
                "policy_map values must be non-empty strings: " + ", ".join(invalid)
            )

    @classmethod
    def from_dict(cls, data: dict | None) -> "RouterConfig":
        data = data or {}
        hysteresis = data.get("hysteresis") or {}
        config = cls(
            min_dwell_ms=int(data.get("min_dwell_ms", cls.min_dwell_ms)),
            confirm_windows=max(1, int(data.get("confirm_windows", cls.confirm_windows))),
            throughput_min_running=float(
                data.get("throughput_min_running", cls.throughput_min_running)
            ),
            latency_max_util=float(data.get("latency_max_util", cls.latency_max_util)),
            latency_enter_us=float(hysteresis.get("latency_enter_us", cls.latency_enter_us)),
            latency_exit_us=float(hysteresis.get("latency_exit_us", cls.latency_exit_us)),
            throughput_enter_util=float(
                hysteresis.get("throughput_enter_util", cls.throughput_enter_util)
            ),
            throughput_exit_util=float(
                hysteresis.get("throughput_exit_util", cls.throughput_exit_util)
            ),
            idle_enter_util=float(hysteresis.get("idle_enter_util", cls.idle_enter_util)),
            idle_exit_util=float(hysteresis.get("idle_exit_util", cls.idle_exit_util)),
            idle_exit_runq_us=float(
                hysteresis.get("idle_exit_runq_us", cls.idle_exit_runq_us)
            ),
            latency_wakeup_min=float(
                hysteresis.get("latency_wakeup_min", cls.latency_wakeup_min)
            ),
            learning=LearningConfig.from_dict(data.get("learning")),
            workload_scope=WorkloadScopeConfig.from_dict(data.get("workload_scope")),
        )
        policy_map = data.get("policy_map") or {}
        if policy_map:
            merged = dict(_DEFAULT_POLICY_MAP)
            merged.update({str(key): str(value) for key, value in policy_map.items()})
            config.policy_map = merged
        return config


@dataclass(frozen=True)
class Decision:
    from_class: LoadClass
    load_class: LoadClass
    policy: str
    reason: str
    confidence: float
    confirm_windows: int
    dwell_ms: int
    learning_context: str | None = None
    policy_source: str = "rule"


class Router:
    """Rule state machine: classify → confirm N windows → respect min dwell → switch."""

    def __init__(
        self,
        config: RouterConfig | None = None,
        current: LoadClass = LoadClass.MIXED,
        effective_cpus: int | None = None,
    ):
        self.config = config or RouterConfig()
        self.current = current
        self.effective_cpus = effective_cpus
        self.learning = ContextualBandit(self.config.learning)
        self._available_policies: set[str] | None = None
        self._pending: LoadClass | None = None
        self._pending_count = 0
        self._last_switch_ts: int | None = None
        self._snapshot: tuple[LoadClass, int | None, LoadClass | None, int] | None = None
        self._rejected_until: dict[str, int] = {}

    def classify(self, observation: Observation, current: LoadClass | None = None) -> LoadClass:
        current = self.current if current is None else current
        config = self.config

        util = observation.util
        if config.workload_scope.enabled:
            scoped = workload_util(
                observation,
                effective_cpus=self.effective_cpus,
                cgroup_name=config.workload_scope.cgroup_name,
            )
            if scoped is None:
                # 缺测不按 0 处理：跳过本窗口分类，保持当前类。
                return current
            util = scoped

        # 延迟敏感信号优先于 IDLE：低 util 但持续高唤醒率说明有请求/突发负载在跑
        # （HTTP wrk2 ~6.5k/s、Redis 突发 ~5k–28k/s），不能判 IDLE。wakeup_rate 与
        # 调度器无关，因此同一个负载在 default（runq 低）和 rusty（runq 高）下都能
        # 一致地逃出 IDLE，消除 IDLE 滞回（当前调度器把 runq 压低时被锁死在 IDLE）。
        if (
            observation.wakeup_rate >= config.latency_wakeup_min
            and util < config.latency_max_util
        ):
            return LoadClass.LATENCY

        idle_threshold = (
            config.idle_exit_util if current is LoadClass.IDLE else config.idle_enter_util
        )
        idle_runq_threshold = (
            config.idle_exit_runq_us
            if current is LoadClass.IDLE
            else config.latency_enter_us
        )
        # IDLE 需要"整机不忙"且"无排队延迟"同时成立；仅利用率低但 runq 高时不应判
        # idle。退出 IDLE 的 util/runq 门槛都高于进入门槛，过滤低 util 阶段的噪声尖峰。
        if (
            util < idle_threshold
            and observation.runq_p99_us < idle_runq_threshold
        ):
            return LoadClass.IDLE

        throughput_threshold = (
            config.throughput_exit_util
            if current is LoadClass.THROUGHPUT
            else config.throughput_enter_util
        )
        if (
            util >= throughput_threshold
            and observation.nr_running >= config.throughput_min_running
        ):
            return LoadClass.THROUGHPUT

        latency_threshold = (
            config.latency_exit_us
            if current is LoadClass.LATENCY
            else config.latency_enter_us
        )
        if (
            observation.runq_p99_us >= latency_threshold
            and util < config.latency_max_util
            and util >= config.idle_enter_util
        ):
            return LoadClass.LATENCY

        return LoadClass.MIXED

    def decide(
        self, observation: Observation, allow_same_class: bool = False
    ) -> Decision | None:
        candidate = self.classify(observation)
        if candidate is self.current and not allow_same_class:
            self._pending = None
            self._pending_count = 0
            return None

        if candidate is self._pending:
            self._pending_count += 1
        else:
            self._pending = candidate
            self._pending_count = 1

        dwell_ms = (
            observation.ts - self._last_switch_ts
            if self._last_switch_ts is not None
            else 10**9
        )
        if (
            self._pending_count < self.config.confirm_windows
            or dwell_ms < self.config.min_dwell_ms
        ):
            return None

        static_policy = self.config.policy_map[candidate.value]
        learning_context = self.learning.context_key(candidate.value, observation)
        policy = self.learning.select(
            learning_context,
            candidate.value,
            static_policy,
            self._available_policies,
        )
        rejected_until = self._rejected_until.get(policy)
        if rejected_until is not None:
            if observation.ts < rejected_until:
                self._pending = None
                self._pending_count = 0
                return None
            del self._rejected_until[policy]
        decision = Decision(
            from_class=self.current,
            load_class=candidate,
            policy=policy,
            reason=(
                f"util={observation.util:.2f} nr_running={observation.nr_running:.1f} "
                f"runq_p99_us={observation.runq_p99_us:.0f}"
            ),
            confidence=self._confidence(candidate, observation),
            confirm_windows=self._pending_count,
            dwell_ms=dwell_ms,
            learning_context=learning_context,
            policy_source="learning" if self.learning.enabled else "rule",
        )
        self._snapshot = (self.current, self._last_switch_ts, self._pending, self._pending_count)
        self.current = candidate
        self._last_switch_ts = observation.ts
        self._pending = None
        self._pending_count = 0
        return decision

    def rollback(self, ts: int | None = None) -> None:
        """Undo the last decision after an apply or verification failure.

        The confirm counter is reset so a retry needs fresh evidence instead of
        hammering a failing backend on the next window. A verification rollback
        passes the current window ``ts`` so the minimum dwell starts again.
        """
        if self._snapshot is None:
            return
        self.current, previous_ts, _, _ = self._snapshot
        self._last_switch_ts = previous_ts if ts is None else ts
        self._pending = None
        self._pending_count = 0
        self._snapshot = None

    def reject_policy(self, policy: str, until_ts: int) -> None:
        """Suppress a policy after verification rollback until ``until_ts``."""
        self._rejected_until[policy] = until_ts

    def reload_config(self, config: RouterConfig) -> None:
        """Swap thresholds at runtime without losing the current class or dwell.

        Pending confirm windows are discarded: they were counted against the old
        thresholds and must not carry over into the new ones.
        """
        self.config = config
        self.learning.reconfigure(config.learning)
        self._pending = None
        self._pending_count = 0
        self._rejected_until.clear()

    def validate_policies(self, available: Iterable[str]) -> None:
        """Fail fast when a profile maps to a policy the backend cannot serve."""
        allowed = {str(name) for name in available}
        if not allowed:
            return
        allowed.add(DEFAULT_POLICY)
        missing = sorted(set(self.config.policy_map.values()) - allowed)
        if missing:
            raise ValueError(
                "router.policy_map references policies not provided by backend: "
                + ", ".join(missing)
            )
        self._available_policies = allowed

    def record_reward(
        self,
        load_class: LoadClass,
        policy: str,
        reward: float,
        context: str | None = None,
    ) -> bool:
        """Feed an apply/verification outcome back to the contextual bandit."""
        if context is None:
            context = self.learning.context_key(load_class.value, None)
        return self.learning.update(context, policy, reward)

    def force_current(self, load_class: LoadClass) -> None:
        """Replay only: pin router state to the recorded pre-decision class."""
        self.current = load_class

    def prime_pending(self, load_class: LoadClass, count: int) -> None:
        """Replay only: restore the confirm-window count observed in the original run."""
        self._pending = load_class
        self._pending_count = max(0, count)

    def reset(self) -> None:
        self.current = LoadClass.MIXED
        self._pending = None
        self._pending_count = 0
        self._last_switch_ts = None
        self._snapshot = None

    def _confidence(self, load_class: LoadClass, observation: Observation) -> float:
        config = self.config
        if load_class is LoadClass.IDLE:
            base = max(config.idle_enter_util, 1e-6)
            return round(min(1.0, max(0.0, (base - observation.util) / base)), 3)
        if load_class is LoadClass.THROUGHPUT:
            span = max(1.0 - config.throughput_enter_util, 1e-6)
            margin = (observation.util - config.throughput_enter_util) / span
            return round(0.6 + 0.4 * min(1.0, max(0.0, margin)), 3)
        if load_class is LoadClass.LATENCY:
            span = max(config.latency_enter_us, 1e-6)
            margin = (observation.runq_p99_us - config.latency_enter_us) / span
            return round(0.6 + 0.4 * min(1.0, max(0.0, margin)), 3)
        return 0.5
