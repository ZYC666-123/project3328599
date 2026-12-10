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

    @classmethod
    def from_dict(cls, data: dict | None) -> "VerificationConfig":
        data = data or {}
        return cls(
            enabled=bool(data.get("enabled", False)),
            warmup_windows=max(0, int(data.get("warmup_windows", 1))),
            sample_windows=max(1, int(data.get("sample_windows", 3))),
            max_regression_pct=max(0.0, float(data.get("max_regression_pct", 15.0))),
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

    def to_dict(self) -> dict:
        return {"ok": self.ok, "reason": self.reason, "checks": list(self.checks)}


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
        if not self.config.enabled or to_class is LoadClass.IDLE:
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
        for metric in self._metrics(pending.to_class):
            baseline = float(getattr(pending.baseline, metric))
            observed = float(median(getattr(item, metric) for item in pending.samples))
            if metric == "runq_p99_us":
                threshold = baseline * (1 + self.config.max_regression_pct / 100)
                ok = observed <= threshold
            else:
                threshold = baseline * (1 - self.config.max_regression_pct / 100)
                ok = observed >= threshold
            checks.append(
                {
                    "metric": metric,
                    "baseline": round(baseline, 3),
                    "observed": round(observed, 3),
                    "threshold": round(threshold, 3),
                    "ok": ok,
                }
            )

        ok = all(check["ok"] for check in checks)
        failed = [check for check in checks if not check["ok"]]
        if ok:
            reason = "post-switch verification passed"
        else:
            reason = "; ".join(
                f"{check['metric']} regressed: baseline={check['baseline']} "
                f"observed={check['observed']} threshold={check['threshold']}"
                for check in failed
            )
        return VerificationResult(ok=ok, reason=reason, checks=tuple(checks))

    @staticmethod
    def _metrics(load_class: LoadClass) -> tuple[str, ...]:
        if load_class is LoadClass.LATENCY:
            return ("runq_p99_us",)
        if load_class is LoadClass.THROUGHPUT:
            return ("util",)
        if load_class is LoadClass.MIXED:
            return ("runq_p99_us", "util")
        return ()
