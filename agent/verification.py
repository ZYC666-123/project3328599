# SPDX-License-Identifier: Apache-2.0
"""Post-switch performance verification and rollback decisions."""

from __future__ import annotations

from dataclasses import dataclass, field
from statistics import median

from .models import Observation
from .router import LoadClass


@dataclass(frozen=True)
class VerificationConfig:
    enabled: bool = False
    warmup_windows: int = 1
    sample_windows: int = 3
    max_regression_pct: float = 15.0
    # 低 runq 阶段的绝对噪声下限，与 router.latency_enter_us 默认口径对齐；
    # 低于该值的 p99 变化不视为性能退化。
    runq_floor_us: float = 2500.0
    # 验效失败回滚后，该 policy 在此冷却期内不再重试（跨负载类生效）。
    retry_cooldown_ms: int = 30000
    # >0 时要求切换后至少有该比例的实测改善，否则视为无收益并回滚；
    # 0 保持旧口径（只需不劣化超过 max_regression_pct）。
    min_improvement_pct: float = 0.0

    @classmethod
    def from_dict(cls, data: dict | None) -> "VerificationConfig":
        data = data or {}
        return cls(
            enabled=bool(data.get("enabled", False)),
            warmup_windows=max(0, int(data.get("warmup_windows", 1))),
            sample_windows=max(1, int(data.get("sample_windows", 3))),
            max_regression_pct=max(0.0, float(data.get("max_regression_pct", 15.0))),
            runq_floor_us=max(0.0, float(data.get("runq_floor_us", 2500.0))),
            retry_cooldown_ms=max(0, int(data.get("retry_cooldown_ms", 30000))),
            min_improvement_pct=max(0.0, float(data.get("min_improvement_pct", 0.0))),
        )


@dataclass
class PendingVerification:
    from_class: LoadClass
    to_class: LoadClass
    from_policy: str | None
    policy: str
    baseline: Observation
    warmup_left: int
    sample_windows: int
    samples: list[Observation] = field(default_factory=list)


@dataclass(frozen=True)
class VerificationResult:
    ok: bool
    reason: str
    checks: tuple[dict, ...]
    score: float = 0.0

    def to_dict(self) -> dict:
        return {
            "ok": self.ok,
            "reason": self.reason,
            "score": self.score,
            "checks": list(self.checks),
        }


class Verifier:
    def __init__(self, config: VerificationConfig | None = None):
        self.config = config or VerificationConfig()

    def start(
        self,
        from_class: LoadClass,
        to_class: LoadClass,
        from_policy: str | None,
        policy: str,
        baseline: Observation,
    ) -> PendingVerification | None:
        if not self.config.enabled:
            return None
        return PendingVerification(
            from_class=from_class,
            to_class=to_class,
            from_policy=from_policy,
            policy=policy,
            baseline=baseline,
            warmup_left=self.config.warmup_windows,
            sample_windows=self.config.sample_windows,
        )

    def observe(
        self,
        pending: PendingVerification,
        observation: Observation,
    ) -> VerificationResult | None:
        if pending.warmup_left > 0:
            pending.warmup_left -= 1
            return None
        pending.samples.append(observation)
        if len(pending.samples) < pending.sample_windows:
            return None
        return self._evaluate(pending)

    def _evaluate(self, pending: PendingVerification) -> VerificationResult:
        checks: list[dict] = []
        improvements: list[float] = []
        for metric in self._metrics(pending.to_class):
            baseline = float(getattr(pending.baseline, metric))
            observed = float(median(getattr(item, metric) for item in pending.samples))
            if metric == "runq_p99_us":
                floor = self.config.runq_floor_us
                threshold = max(
                    baseline * (1 + self.config.max_regression_pct / 100),
                    floor,
                )
                ok = observed <= threshold
                # 低于噪声下限时没有可比信号：不奖励也不惩罚到基线以下的值。
                if baseline < floor and observed <= floor:
                    improvement = 0.0
                else:
                    improvement = self._improvement(
                        metric, max(baseline, floor), observed
                    )
            else:
                threshold = baseline * (1 - self.config.max_regression_pct / 100)
                ok = observed >= threshold
                improvement = self._improvement(metric, baseline, observed)
            improvements.append(improvement)
            checks.append(
                {
                    "metric": metric,
                    "baseline": round(baseline, 3),
                    "observed": round(observed, 3),
                    "threshold": round(threshold, 3),
                    "improvement_pct": round(improvement * 100, 3),
                    "ok": ok,
                }
            )

        ok = all(check["ok"] for check in checks)
        failed = [check for check in checks if not check["ok"]]
        best_improvement_pct = min(improvements) * 100 if improvements else 0.0
        if not ok:
            reason = "; ".join(
                f"{check['metric']} regressed: baseline={check['baseline']} "
                f"observed={check['observed']} threshold={check['threshold']}"
                for check in failed
            )
        elif (
            self.config.min_improvement_pct > 0
            and best_improvement_pct < self.config.min_improvement_pct
        ):
            ok = False
            reason = (
                f"no measurable improvement: best={best_improvement_pct:.3f}% "
                f"< required={self.config.min_improvement_pct}%"
            )
        else:
            reason = "post-switch verification passed"
        return VerificationResult(
            ok=ok,
            reason=reason,
            checks=tuple(checks),
            score=self._score(improvements),
        )

    @staticmethod
    def _improvement(metric: str, baseline: float, observed: float) -> float:
        if metric == "runq_p99_us":
            if baseline > 0:
                return (baseline - observed) / baseline
            return 0.0 if observed <= 0 else -1.0
        if baseline > 0:
            return (observed - baseline) / baseline
        return 0.0 if observed <= 0 else 1.0

    def _score(self, improvements: list[float]) -> float:
        if not improvements:
            return 0.0
        scale = max(0.01, abs(self.config.max_regression_pct) / 100)
        score = min(improvements) / scale
        return round(max(-1.0, min(1.0, score)), 3)

    @staticmethod
    def _metrics(load_class: LoadClass) -> tuple[str, ...]:
        if load_class in (LoadClass.IDLE, LoadClass.LATENCY):
            return ("runq_p99_us",)
        if load_class is LoadClass.THROUGHPUT:
            # 编译型吞吐场景的 runq 随批次阶段波动大，只以利用率回归判定。
            return ("util",)
        if load_class is LoadClass.MIXED:
            return ("runq_p99_us", "util")
        return ()
