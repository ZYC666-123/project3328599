# SPDX-License-Identifier: Apache-2.0
"""The agent loop: observe → classify → apply → log → rollback/degrade."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Callable

from .backend import BackendError, SchedulerBackend
from .cgroup import DegradationController, NoopDegradation
from .decisions import DecisionLog
from .models import DEFAULT_POLICY, ApplyResult, ErrorCode, Observation
from .observer import Observer
from .router import LoadClass, Router, RouterConfig
from .scope import workload_util
from .verification import (
    PendingVerification,
    VerificationConfig,
    VerificationResult,
    Verifier,
)

ReloadLoader = Callable[[], tuple[RouterConfig, VerificationConfig]]


def policy_name(ops: str | None) -> str:
    """Map disabled scheduling (ops=null) to the log/profile sentinel `default`."""
    return DEFAULT_POLICY if ops is None else ops


@dataclass
class LoopStats:
    windows: int = 0
    decisions: int = 0
    applied: int = 0
    failed: int = 0
    rollbacks: int = 0
    noops: int = 0
    learning_updates: int = 0
    degraded: bool = False
    requested_windows: int | None = None
    observed_windows: int = 0
    empty_windows: int = 0
    observation_errors: int = 0
    status_errors: int = 0
    log_errors: int = 0
    switching_windows: int = 0
    degraded_windows: int = 0
    first_ts: int | None = None
    last_ts: int | None = None
    window_ms: int = 1000
    ts_regressions: int = 0
    duplicate_ts: int = 0
    ts_gaps: int = 0
    max_gap_ms: int = 0
    scope_missing_windows: int = 0


class AgentLoop:
    def __init__(
        self,
        backend: SchedulerBackend,
        observer: Observer,
        router: Router,
        log: DecisionLog,
        interval_ms: int = 1000,
        echo: bool = True,
        degradation: DegradationController | None = None,
        verification: VerificationConfig | None = None,
        reload_loader: ReloadLoader | None = None,
    ):
        self.backend = backend
        self.observer = observer
        self.router = router
        self.log = log
        self.interval_ms = interval_ms
        self.echo = echo
        self.degradation = degradation or NoopDegradation()
        self.verifier = Verifier(verification)
        self._pending_verification: PendingVerification | None = None
        self._pending_learning: tuple[LoadClass, str, str | None] | None = None
        self._reload_loader = reload_loader
        self._reload_requested = False
        self._stop_requested = False
        self._stop_reason: str | None = None
        # No policy has been confirmed active yet; the first decision may need
        # to apply even when the classified class equals the router's default.
        self._bootstrap_pending = True
        self._warned_scope_missing = False

    def request_reload(self) -> None:
        """Ask the loop to re-read routing settings at the next window boundary."""
        self._reload_requested = True

    def request_stop(self, reason: str = "requested") -> None:
        """Ask the loop to stop at the next window boundary."""
        if not self._stop_requested:
            self._stop_reason = reason
        self._stop_requested = True

    @property
    def stop_requested(self) -> bool:
        return self._stop_requested

    @property
    def stop_reason(self) -> str | None:
        return self._stop_reason

    def _maybe_reload(self) -> None:
        if not self._reload_requested:
            return
        self._reload_requested = False
        if self._reload_loader is None:
            return
        try:
            router_config, verification = self._reload_loader()
        except Exception as exc:  # A bad edit must not stop the running loop.
            self._say(f"profile reload failed, keeping current settings: {exc}")
            return
        list_policies = getattr(self.backend, "list_policies", None)
        available: set[str] | None = None
        if list_policies is not None:
            try:
                available = {policy.name for policy in list_policies()}
            except BackendError:
                available = None
            missing = (
                sorted(
                    set(router_config.policy_map.values())
                    - available
                    - {DEFAULT_POLICY}
                )
                if available
                else []
            )
            if missing:
                self._say(
                    "profile reload rejected; policy_map references unavailable "
                    "policies: " + ", ".join(missing)
                )
                return
        self.router.reload_config(router_config)
        if available:
            self.router.validate_policies(available)
        self.verifier.config = verification
        self._say("profile reloaded; new thresholds apply to future decisions")

    def run(self, steps: int | None = None, interval_s: float | None = None) -> LoopStats:
        interval = interval_s if interval_s is not None else self.interval_ms / 1000
        stats = LoopStats(requested_windows=steps)
        degraded = False

        while (steps is None or stats.windows < steps) and not self._stop_requested:
            self._maybe_reload()
            stats.windows += 1
            try:
                observation = self.observer.next_observation()
            except OSError as exc:
                stats.observation_errors += 1
                self._say(f"observation unavailable: {exc}")
                self._sleep(interval)
                continue
            if observation is None:
                stats.empty_windows += 1
                self._sleep(interval)
                continue
            stats.observed_windows += 1
            self._account_observation(stats, observation)

            try:
                status = self.backend.status()
            except BackendError as exc:
                stats.status_errors += 1
                self._say(f"status unavailable: {exc}")
                self._sleep(interval)
                continue

            if status.fallback and not degraded:
                degraded = True
                self._pending_verification = None
                self._pending_learning = None
                self._enter_degraded(
                    observation,
                    "fallback",
                    status.ops,
                    "watchdog fallback",
                    stats,
                    "watchdog fallback",
                    reset_router=True,
                )

            if status.switching:
                # Samples during enabling/disabling are discarded (see interface.md §4).
                stats.switching_windows += 1
                self._sleep(interval)
                continue
            if degraded:
                stats.degraded_windows += 1
                self._sleep(interval)
                continue

            if self._pending_verification is not None:
                pending = self._pending_verification
                verification = self.verifier.observe(pending, observation)
                if verification is None:
                    self._sleep(interval)
                    continue
                self._pending_verification = None
                learning = self._pending_learning
                self._pending_learning = None
                reward = self._verification_reward(verification)
                if verification.ok:
                    if learning is not None:
                        self._record_learning(*learning, reward, stats)
                    self._say(f"post-switch verification passed for {pending.policy}")
                else:
                    if learning is not None:
                        self._record_learning(*learning, reward, stats)
                    if self._handle_verification_failure(
                        pending, observation, verification, stats
                    ):
                        degraded = True
                self._sleep(interval)
                continue

            scope_config = self.router.config.workload_scope
            if scope_config.enabled and workload_util(
                observation,
                effective_cpus=self.router.effective_cpus,
                cgroup_name=scope_config.cgroup_name,
            ) is None:
                stats.scope_missing_windows += 1
                if not self._warned_scope_missing:
                    self._warned_scope_missing = True
                    self._say(
                        "workload_scope enabled but observation lacks cgroup data; "
                        "classification skipped and current class kept "
                        f"(cgroup_name={scope_config.cgroup_name})"
                    )
                self._sleep(interval)
                continue

            decision = self.router.decide(
                observation, allow_same_class=self._bootstrap_pending
            )
            if decision is None:
                self._sleep(interval)
                continue

            try:
                result = self.backend.apply(decision.policy, {})
            except BackendError as exc:
                result = ApplyResult.failure(ErrorCode.UNKNOWN, str(exc))

            active_policy = policy_name(status.ops)
            noop = result.ok and active_policy == decision.policy
            stats.decisions += 1
            self._append_log(
                {
                    "ts": observation.ts,
                    "trigger": "router",
                    "load_class_from": decision.from_class.value,
                    "load_class_to": decision.load_class.value,
                    "policy_from": active_policy,
                    "policy_to": decision.policy,
                    "reason": decision.reason,
                    "confidence": decision.confidence,
                    "confirm_windows": decision.confirm_windows,
                    "dwell_ms": decision.dwell_ms,
                    "policy_source": decision.policy_source,
                    "learning_context": decision.learning_context,
                    "apply": {
                        "ok": result.ok,
                        "noop": noop,
                        "switch_ms": result.switch_ms,
                        "error": result.error,
                    },
                    "fallback": status.fallback,
                    "degraded": degraded,
                    "features": observation.to_dict(include_cgroups=True),
                },
                stats,
            )

            if result.ok:
                self._bootstrap_pending = False
                if noop:
                    stats.noops += 1
                    self._pending_verification = None
                    self._pending_learning = None
                    # noop 也给 incumbent 一条反馈：停留无劣化即“可接受”，否则
                    # bandit 永远学不到 incumbent（默认策略）的好坏，退化成固定规则。
                    self._record_learning(
                        decision.load_class,
                        decision.policy,
                        decision.learning_context,
                        self._noop_reward(),
                        stats,
                    )
                    self._say(
                        f"class {decision.from_class.value} -> {decision.load_class.value}: "
                        f"{decision.policy} already active, no switch"
                    )
                else:
                    stats.applied += 1
                    self._pending_verification = self.verifier.start(
                        decision.from_class,
                        decision.load_class,
                        status.ops,
                        decision.policy,
                        observation,
                    )
                    if self._pending_verification is None:
                        self._record_learning(
                            decision.load_class,
                            decision.policy,
                            decision.learning_context,
                            1.0,
                            stats,
                        )
                    else:
                        self._pending_learning = (
                            decision.load_class,
                            decision.policy,
                            decision.learning_context,
                        )
                    self._say(
                        f"switch {decision.from_class.value} -> {decision.load_class.value}: "
                        f"{active_policy} -> {decision.policy} "
                        f"({result.switch_ms} ms, conf {decision.confidence})"
                    )
            else:
                stats.failed += 1
                self._record_learning(
                    decision.load_class,
                    decision.policy,
                    decision.learning_context,
                    -1.0,
                    stats,
                )
                self.router.rollback()
                code = (result.error or {}).get("code")
                if code == ErrorCode.NOT_SUPPORTED.value:
                    degraded = True
                    self._enter_degraded(
                        observation,
                        "degraded",
                        status.ops,
                        "sched_ext not supported",
                        stats,
                        "E_NOT_SUPPORTED",
                    )
                else:
                    self._say(f"apply {decision.policy} failed: {result.error}")

            self._sleep(interval)

        return stats

    def _handle_verification_failure(
        self,
        pending: PendingVerification,
        observation: Observation,
        verification: VerificationResult,
        stats: LoopStats,
    ) -> bool:
        """Restore the pre-switch policy and log the rollback decision."""
        stats.rollbacks += 1
        result = self._restore_policy(pending.from_policy)
        self.router.rollback(observation.ts)
        cooldown_ms = self.verifier.config.retry_cooldown_ms
        if cooldown_ms > 0:
            self.router.reject_policy(
                pending.policy, observation.ts + cooldown_ms
            )
        if pending.from_policy is None or pending.from_class is pending.to_class:
            self._bootstrap_pending = True
        self._append_log(
            {
                "ts": observation.ts,
                "trigger": "rollback",
                "load_class_from": pending.to_class.value,
                "load_class_to": pending.from_class.value,
                "policy_from": pending.policy,
                "policy_to": policy_name(pending.from_policy),
                "reason": verification.reason,
                "confidence": None,
                "confirm_windows": None,
                "dwell_ms": None,
                "apply": {
                    "ok": result.ok,
                    "switch_ms": result.switch_ms,
                    "error": result.error,
                },
                "fallback": False,
                "degraded": False,
                "verification": verification.to_dict(),
                "features": observation.to_dict(include_cgroups=True),
            },
            stats,
        )

        target = policy_name(pending.from_policy)
        if result.ok:
            self._say(f"post-switch verification failed -> rollback to {target}")
            return False

        stats.failed += 1
        self._say(f"rollback to {target} failed: {result.error}")
        self._enter_degraded(
            observation,
            "degraded",
            pending.policy,
            "verification rollback failed",
            stats,
            "verification rollback failed",
        )
        return True

    def _restore_policy(self, policy: str | None) -> ApplyResult:
        try:
            if policy and policy != DEFAULT_POLICY:
                return self.backend.apply(policy, {})
            self.backend.unload()
            return ApplyResult(ok=True, ops=None, switch_ms=0, state="disabled")
        except BackendError as exc:
            return ApplyResult.failure(ErrorCode.UNKNOWN, str(exc))

    @staticmethod
    def _account_observation(stats: LoopStats, observation: Observation) -> None:
        ts = observation.ts
        window_ms = max(1, observation.window_ms or stats.window_ms)
        stats.window_ms = window_ms
        if stats.first_ts is None:
            stats.first_ts = ts
        else:
            previous = stats.last_ts
            if previous is not None:
                delta = ts - previous
                if delta < 0:
                    stats.ts_regressions += 1
                elif delta == 0:
                    stats.duplicate_ts += 1
                elif delta > window_ms * 1.5:
                    stats.ts_gaps += 1
                    stats.max_gap_ms = max(stats.max_gap_ms, delta)
        stats.last_ts = ts

    def _noop_reward(self) -> float:
        if self.router.config.learning.reward_mode == "graded":
            return 0.0
        return 1.0

    def _verification_reward(self, verification: VerificationResult) -> float:
        if self.router.config.learning.reward_mode != "graded":
            return 1.0 if verification.ok else -1.0
        reward = max(-1.0, min(1.0, float(verification.score)))
        if abs(reward) < 0.05:
            return 0.05 if verification.ok else -0.05
        return reward

    def _record_learning(
        self,
        load_class: LoadClass,
        policy: str,
        context: str | None,
        reward: float,
        stats: LoopStats,
    ) -> None:
        record = getattr(self.router, "record_reward", None)
        if record is None:
            return
        if record(load_class, policy, reward, context=context):
            stats.learning_updates += 1

    def _enter_degraded(
        self,
        observation: Observation,
        trigger: str,
        ops: str | None,
        reason: str,
        stats: LoopStats,
        message: str,
        reset_router: bool = False,
    ) -> None:
        self._pending_verification = None
        self._pending_learning = None
        stats.degraded = True
        previous_class = self.router.current
        if reset_router:
            self.router.reset()

        try:
            outcome = self.degradation.apply()
        except Exception as exc:  # The degradation path must not take down the loop.
            outcome = {
                "ok": False,
                "applied": False,
                "error": f"{type(exc).__name__}: {exc}",
            }

        self._append_log(
            self._event_record(
                observation,
                trigger,
                ops,
                reason,
                from_class=previous_class,
                degradation=outcome,
            ),
            stats,
        )
        detail = (
            "applied"
            if outcome.get("applied")
            else outcome.get("reason") or outcome.get("error") or "not applied"
        )
        self._say(f"{message} -> degraded mode ({detail})")

    def _event_record(
        self,
        observation: Observation,
        trigger: str,
        ops: str | None,
        reason: str,
        from_class: LoadClass | None = None,
        degradation: dict | None = None,
    ) -> dict:
        return {
            "ts": observation.ts,
            "trigger": trigger,
            "load_class_from": (
                from_class if from_class is not None else self.router.current
            ).value,
            "load_class_to": None,
            "policy_from": policy_name(ops),
            "policy_to": None,
            "reason": reason,
            "confidence": None,
            "confirm_windows": None,
            "dwell_ms": None,
            "apply": None,
            "fallback": trigger == "fallback",
            "degraded": True,
            "degradation": degradation,
            "features": observation.to_dict(include_cgroups=True),
        }

    def _append_log(self, record: dict, stats: LoopStats) -> None:
        try:
            self.log.append(record)
        except OSError as exc:
            stats.log_errors += 1
            self._say(f"decision log unavailable: {exc}")

    def _say(self, message: str) -> None:
        if self.echo:
            print(f"[ace] {message}", flush=True)

    @staticmethod
    def _sleep(seconds: float) -> None:
        if seconds > 0:
            time.sleep(seconds)
