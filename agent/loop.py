# SPDX-License-Identifier: Apache-2.0
"""The agent loop: observe → classify → apply → log → rollback/degrade."""

from __future__ import annotations

import time
from dataclasses import dataclass

from .backend import BackendError, SchedulerBackend
from .decisions import DecisionLog
from .models import ApplyResult, ErrorCode, Observation
from .observer import Observer
from .router import Router


@dataclass
class LoopStats:
    windows: int = 0
    decisions: int = 0
    applied: int = 0
    failed: int = 0
    degraded: bool = False


class AgentLoop:
    def __init__(
        self,
        backend: SchedulerBackend,
        observer: Observer,
        router: Router,
        log: DecisionLog,
        interval_ms: int = 1000,
        echo: bool = True,
    ):
        self.backend = backend
        self.observer = observer
        self.router = router
        self.log = log
        self.interval_ms = interval_ms
        self.echo = echo

    def run(self, steps: int | None = None, interval_s: float | None = None) -> LoopStats:
        interval = interval_s if interval_s is not None else self.interval_ms / 1000
        stats = LoopStats()
        degraded = False

        while steps is None or stats.windows < steps:
            stats.windows += 1
            observation = self.observer.next_observation()
            if observation is None:
                self._sleep(interval)
                continue

            try:
                status = self.backend.status()
            except BackendError as exc:
                self._say(f"status unavailable: {exc}")
                self._sleep(interval)
                continue

            if status.fallback and not degraded:
                degraded = True
                stats.degraded = True
                self.log.append(
                    self._event_record(observation, "fallback", status.ops, "watchdog fallback")
                )
                self.router.reset()
                self._say("watchdog fallback -> degraded mode (cgroup control only)")

            if status.switching:
                # Samples during enabling/disabling are discarded (see interface.md §4).
                self._sleep(interval)
                continue
            if degraded:
                self._sleep(interval)
                continue

            decision = self.router.decide(observation)
            if decision is None:
                self._sleep(interval)
                continue

            try:
                result = self.backend.apply(decision.policy, {})
            except BackendError as exc:
                result = ApplyResult.failure(ErrorCode.UNKNOWN, str(exc))

            stats.decisions += 1
            self.log.append(
                {
                    "ts": observation.ts,
                    "trigger": "router",
                    "load_class_from": decision.from_class.value,
                    "load_class_to": decision.load_class.value,
                    "policy_from": status.ops,
                    "policy_to": decision.policy,
                    "reason": decision.reason,
                    "confidence": decision.confidence,
                    "confirm_windows": decision.confirm_windows,
                    "dwell_ms": decision.dwell_ms,
                    "apply": {
                        "ok": result.ok,
                        "switch_ms": result.switch_ms,
                        "error": result.error,
                    },
                    "fallback": status.fallback,
                    "degraded": degraded,
                    "features": observation.to_dict(),
                }
            )

            if result.ok:
                stats.applied += 1
                self._say(
                    f"switch {decision.from_class.value} -> {decision.load_class.value}: "
                    f"{status.ops or 'eevdf'} -> {decision.policy} "
                    f"({result.switch_ms} ms, conf {decision.confidence})"
                )
            else:
                stats.failed += 1
                self.router.rollback()
                code = (result.error or {}).get("code")
                if code == ErrorCode.NOT_SUPPORTED.value:
                    degraded = True
                    stats.degraded = True
                    self.log.append(
                        self._event_record(
                            observation, "degraded", status.ops, "sched_ext not supported"
                        )
                    )
                    self._say("E_NOT_SUPPORTED -> degraded mode (cgroup control only)")
                else:
                    self._say(f"apply {decision.policy} failed: {result.error}")

            self._sleep(interval)

        return stats

    def _event_record(
        self, observation: Observation, trigger: str, ops: str | None, reason: str
    ) -> dict:
        return {
            "ts": observation.ts,
            "trigger": trigger,
            "load_class_from": self.router.current.value,
            "load_class_to": None,
            "policy_from": ops,
            "policy_to": None,
            "reason": reason,
            "confidence": None,
            "confirm_windows": None,
            "dwell_ms": None,
            "apply": None,
            "fallback": trigger == "fallback",
            "degraded": True,
            "features": observation.to_dict(),
        }

    def _say(self, message: str) -> None:
        if self.echo:
            print(f"[ace] {message}", flush=True)

    @staticmethod
    def _sleep(seconds: float) -> None:
        if seconds > 0:
            time.sleep(seconds)
