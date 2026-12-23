# SPDX-License-Identifier: Apache-2.0
"""Run-summary data-quality accounting (docs/interface.md §6.2)."""

from __future__ import annotations

from pathlib import Path

from .loop import LoopStats

SCHEMA_VERSION = "0.2"
MIN_COVERAGE = 0.8
WARN_COVERAGE = 0.95
DEFAULT_SUMMARY_NAME = "agent-summary.json"


def summary_path_for_log(log_path: str | Path) -> Path:
    """Return the standard summary path beside a decisions log."""
    return Path(log_path).with_name(DEFAULT_SUMMARY_NAME)


def _ratio(numerator: int, denominator: int | None) -> float | None:
    if denominator is None or denominator <= 0:
        return None
    return round(numerator / float(denominator), 4)


def _source_quality(source: dict | None) -> dict | None:
    if source is None:
        return None
    keys = (
        "missing_polls",
        "read_errors",
        "rotations",
        "truncations",
        "backlog_reads_limited",
        "oversized_partials_dropped",
        "invalid_records",
        "skipped_records",
    )
    quality: dict[str, str | int] = {"kind": str(source.get("kind", "unknown"))}
    for key in keys:
        quality[key] = int(source.get(key, 0) or 0)
    return quality


def build_data_quality(stats: LoopStats, source: dict | None = None) -> dict:
    """Turn loop/observer counters into a stable, machine-readable verdict."""
    requested = stats.requested_windows
    expected = requested if requested is not None else stats.windows
    usable = max(
        0,
        stats.observed_windows - stats.switching_windows - stats.degraded_windows,
    )
    coverage = _ratio(stats.observed_windows, expected)
    usable_ratio = _ratio(usable, expected)
    span_ms = (
        max(0, stats.last_ts - stats.first_ts)
        if stats.first_ts is not None and stats.last_ts is not None
        else 0
    )
    span_expected = (
        span_ms // max(1, stats.window_ms) + 1 if stats.observed_windows else 0
    )
    timestamp_coverage = (
        min(1.0, round(stats.observed_windows / float(span_expected), 4))
        if span_expected
        else None
    )

    quality = _source_quality(source)
    source_errors = quality or {}
    invalid_reasons: list[str] = []
    warnings: list[str] = []

    if stats.observed_windows == 0:
        invalid_reasons.append("no observation windows")
    if usable == 0 and stats.observed_windows > 0:
        invalid_reasons.append("no usable observation windows")
    if coverage is not None and coverage < MIN_COVERAGE:
        invalid_reasons.append(
            f"observation coverage {coverage:.3f} below {MIN_COVERAGE:.2f}"
        )
    if usable_ratio is not None and usable_ratio < MIN_COVERAGE:
        invalid_reasons.append(
            f"usable coverage {usable_ratio:.3f} below {MIN_COVERAGE:.2f}"
        )
    if timestamp_coverage is not None and timestamp_coverage < MIN_COVERAGE:
        invalid_reasons.append(
            f"timestamp coverage {timestamp_coverage:.3f} below {MIN_COVERAGE:.2f}"
        )

    if coverage is not None and MIN_COVERAGE <= coverage < WARN_COVERAGE:
        warnings.append(f"observation coverage {coverage:.3f} below {WARN_COVERAGE:.2f}")
    if usable_ratio is not None and MIN_COVERAGE <= usable_ratio < WARN_COVERAGE:
        warnings.append(f"usable coverage {usable_ratio:.3f} below {WARN_COVERAGE:.2f}")
    if timestamp_coverage is not None and MIN_COVERAGE <= timestamp_coverage < WARN_COVERAGE:
        warnings.append(
            f"timestamp coverage {timestamp_coverage:.3f} below {WARN_COVERAGE:.2f}"
        )
    if stats.empty_windows:
        warnings.append(f"{stats.empty_windows} empty observation windows")
    if stats.scope_missing_windows:
        warnings.append(
            f"{stats.scope_missing_windows} windows skipped classification "
            "(workload cgroup data missing)"
        )
    if stats.observation_errors:
        warnings.append(f"{stats.observation_errors} observation read errors")
    if stats.status_errors:
        warnings.append(f"{stats.status_errors} backend status errors")
    if stats.log_errors:
        warnings.append(f"{stats.log_errors} decision log write errors")
    if stats.ts_regressions:
        warnings.append(f"{stats.ts_regressions} timestamp regressions")
    if stats.duplicate_ts:
        warnings.append(f"{stats.duplicate_ts} duplicate timestamps")
    if stats.ts_gaps:
        warnings.append(f"{stats.ts_gaps} timestamp gaps (max {stats.max_gap_ms} ms)")
    if source_errors.get("invalid_records"):
        warnings.append(
            f"{source_errors['invalid_records']} invalid observation records"
        )
    if source_errors.get("skipped_records"):
        warnings.append(
            f"{source_errors['skipped_records']} backlog records skipped"
        )
    if source_errors.get("read_errors"):
        warnings.append(f"{source_errors['read_errors']} observer read errors")
    if source_errors.get("missing_polls"):
        warnings.append(f"{source_errors['missing_polls']} polls with missing source file")
    if source_errors.get("backlog_reads_limited"):
        warnings.append(
            f"{source_errors['backlog_reads_limited']} backlog reads were size-limited"
        )
    if source_errors.get("oversized_partials_dropped"):
        warnings.append(
            f"{source_errors['oversized_partials_dropped']} oversized partial records dropped"
        )

    reasons = invalid_reasons + warnings
    if invalid_reasons:
        verdict = "invalid"
    elif warnings:
        verdict = "warn"
    else:
        verdict = "ok"

    return {
        "verdict": verdict,
        "reportable": verdict != "invalid" and not stats.degraded and stats.failed == 0,
        "reasons": reasons,
        "requested_windows": requested,
        "attempted_windows": stats.windows,
        "observed_windows": stats.observed_windows,
        "usable_windows": usable,
        "coverage_ratio": coverage,
        "usable_ratio": usable_ratio,
        "empty_windows": stats.empty_windows,
        "scope_missing_windows": stats.scope_missing_windows,
        "observation_errors": stats.observation_errors,
        "status_errors": stats.status_errors,
        "switching_windows": stats.switching_windows,
        "degraded_windows": stats.degraded_windows,
        "first_ts": stats.first_ts,
        "last_ts": stats.last_ts,
        "observation_span_ms": span_ms,
        "timestamp_coverage_ratio": timestamp_coverage,
        "ts_regressions": stats.ts_regressions,
        "duplicate_ts": stats.duplicate_ts,
        "ts_gaps": stats.ts_gaps,
        "max_gap_ms": stats.max_gap_ms,
        "source": quality,
    }


def observer_diagnostics(observer: object) -> dict | None:
    diagnostics = getattr(observer, "diagnostics", None)
    if not callable(diagnostics):
        return None
    result = diagnostics()
    return result if isinstance(result, dict) else None
