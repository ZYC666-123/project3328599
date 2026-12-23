# SPDX-License-Identifier: Apache-2.0
"""Run-summary data-quality verdicts and their integration with the CLI."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any

import yaml

from agent.cli import main
from agent.loop import LoopStats
from agent.summary import build_data_quality

ROOT = Path(__file__).resolve().parents[1]
PROFILE = ROOT / "config" / "profiles" / "l1.yaml"


def observed_stats(count: int, requested: int | None = None, **kwargs: Any) -> LoopStats:
    requested = count if requested is None else requested
    stats = LoopStats(
        windows=requested,
        requested_windows=requested,
        observed_windows=count,
        first_ts=1_700_000_000_000 if count else None,
        last_ts=1_700_000_000_000 + (count - 1) * 1000 if count else None,
        **kwargs,
    )
    return stats


class TestDataQualityVerdict(unittest.TestCase):
    def test_no_observations_is_invalid(self) -> None:
        stats = LoopStats(windows=3, requested_windows=3, empty_windows=3)

        quality = build_data_quality(stats)

        self.assertEqual(quality["verdict"], "invalid")
        self.assertFalse(quality["reportable"])
        self.assertIn("no observation windows", quality["reasons"])
        self.assertEqual(quality["coverage_ratio"], 0.0)

    def test_partial_coverage_warns_but_stays_reportable(self) -> None:
        stats = observed_stats(9, requested=10, empty_windows=1)

        quality = build_data_quality(stats)

        self.assertEqual(quality["verdict"], "warn")
        self.assertTrue(quality["reportable"])
        self.assertEqual(quality["coverage_ratio"], 0.9)
        self.assertIn("1 empty observation windows", quality["reasons"])

    def test_low_coverage_is_invalid(self) -> None:
        stats = observed_stats(7, requested=10, empty_windows=3)

        quality = build_data_quality(stats)

        self.assertEqual(quality["verdict"], "invalid")
        self.assertFalse(quality["reportable"])
        self.assertIn("observation coverage 0.700 below 0.80", quality["reasons"])

    def test_switching_windows_do_not_count_as_usable(self) -> None:
        stats = observed_stats(4, switching_windows=3)

        quality = build_data_quality(stats)

        self.assertEqual(quality["usable_windows"], 1)
        self.assertEqual(quality["usable_ratio"], 0.25)
        self.assertEqual(quality["verdict"], "invalid")
        self.assertIn("usable coverage 0.250 below 0.80", quality["reasons"])

    def test_timestamp_problems_are_surfaced(self) -> None:
        stats = observed_stats(3, ts_regressions=1, duplicate_ts=1, ts_gaps=1)
        stats.max_gap_ms = 5000

        quality = build_data_quality(stats)

        self.assertEqual(quality["verdict"], "warn")
        self.assertTrue(quality["reportable"])
        self.assertIn("1 timestamp regressions", quality["reasons"])
        self.assertIn("1 duplicate timestamps", quality["reasons"])
        self.assertIn("1 timestamp gaps (max 5000 ms)", quality["reasons"])

    def test_timestamp_coverage_detects_data_holes(self) -> None:
        stats = observed_stats(3)
        assert stats.first_ts is not None
        stats.last_ts = stats.first_ts + 10_000

        quality = build_data_quality(stats)

        self.assertEqual(quality["timestamp_coverage_ratio"], 0.2727)
        self.assertEqual(quality["verdict"], "invalid")
        self.assertIn(
            "timestamp coverage 0.273 below 0.80", quality["reasons"]
        )

    def test_source_diagnostics_are_promoted_to_warnings(self) -> None:
        stats = observed_stats(3)

        quality = build_data_quality(
            stats,
            {
                "kind": "jsonl",
                "invalid_records": 2,
                "skipped_records": 4,
                "read_errors": 1,
            },
        )

        self.assertEqual(quality["verdict"], "warn")
        self.assertEqual(quality["source"]["kind"], "jsonl")
        self.assertEqual(quality["source"]["invalid_records"], 2)
        self.assertIn("2 invalid observation records", quality["reasons"])
        self.assertIn("4 backlog records skipped", quality["reasons"])
        self.assertIn("1 observer read errors", quality["reasons"])

    def test_status_log_and_backlog_warnings_are_visible(self) -> None:
        stats = observed_stats(3, status_errors=1, log_errors=2)

        quality = build_data_quality(
            stats,
            {
                "kind": "jsonl",
                "missing_polls": 1,
                "backlog_reads_limited": 1,
                "oversized_partials_dropped": 1,
            },
        )

        self.assertIn("1 backend status errors", quality["reasons"])
        self.assertIn("2 decision log write errors", quality["reasons"])
        self.assertIn("1 polls with missing source file", quality["reasons"])
        self.assertIn("1 backlog reads were size-limited", quality["reasons"])
        self.assertIn("1 oversized partial records dropped", quality["reasons"])

    def test_failed_or_degraded_runs_are_not_reportable(self) -> None:
        failed = build_data_quality(observed_stats(3, failed=1))
        degraded = build_data_quality(observed_stats(3, degraded=True))

        self.assertEqual(failed["verdict"], "ok")
        self.assertFalse(failed["reportable"])
        self.assertFalse(degraded["reportable"])


def line(ts: int) -> bytes:
    return (
        json.dumps(
            {
                "ts": ts,
                "window_ms": 1000,
                "util": 0.72,
                "nr_running": 3.1,
                "runq_p99_us": 820,
                "wakeup_rate": 1200,
                "ctx_switch_rate": 9800,
                "psi_cpu_some": 0.34,
                "psi_io_some": 0.05,
            }
        )
        + "\n"
    ).encode()


class TestJsonlSummaryIntegration(unittest.TestCase):
    def _profile(self, tmp: Path, observations: Path) -> Path:
        data = yaml.safe_load(PROFILE.read_text(encoding="utf-8"))
        data["observer"] = {"kind": "jsonl", "path": str(observations)}
        path = tmp / "profile.yaml"
        path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
        return path

    def _run(self, profile: Path, tmp: Path, steps: int) -> dict:
        summary = tmp / "agent-summary.json"
        with redirect_stdout(io.StringIO()):
            code = main(
                [
                    "run",
                    "--profile",
                    str(profile),
                    "--steps",
                    str(steps),
                    "--interval",
                    "0",
                    "--log",
                    str(tmp / "decisions.jsonl"),
                    "--summary-json",
                    str(summary),
                    "--quiet",
                ]
            )
        self.assertEqual(code, 0)
        return json.loads(summary.read_text(encoding="utf-8"))

    def test_dirty_jsonl_is_visible_in_summary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            observations = tmp / "observations.jsonl"
            observations.write_bytes(
                b"".join(line(ts) for ts in range(1, 6)) + b"not-json\n"
            )
            profile = self._profile(tmp, observations)

            data = self._run(profile, tmp, steps=1)

            quality = data["data_quality"]
            self.assertEqual(quality["observed_windows"], 1)
            self.assertEqual(quality["verdict"], "warn")
            self.assertTrue(quality["reportable"])
            self.assertEqual(quality["source"]["invalid_records"], 1)
            self.assertEqual(quality["source"]["skipped_records"], 4)
            self.assertIn("1 invalid observation records", quality["reasons"])

    def test_empty_jsonl_is_invalid(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            observations = tmp / "observations.jsonl"
            observations.write_bytes(b"")
            profile = self._profile(tmp, observations)

            data = self._run(profile, tmp, steps=3)

            quality = data["data_quality"]
            self.assertEqual(quality["observed_windows"], 0)
            self.assertEqual(quality["empty_windows"], 3)
            self.assertEqual(quality["verdict"], "invalid")
            self.assertFalse(quality["reportable"])
            self.assertIn("no observation windows", quality["reasons"])


class TestScopeMissingQuality(unittest.TestCase):
    def test_scope_missing_windows_warn_and_count(self) -> None:
        quality = build_data_quality(
            observed_stats(3, scope_missing_windows=3)
        )
        self.assertEqual(quality["scope_missing_windows"], 3)
        self.assertEqual(quality["verdict"], "warn")
        self.assertTrue(quality["reportable"])
        self.assertTrue(
            any("workload cgroup data missing" in reason for reason in quality["reasons"])
        )


if __name__ == "__main__":
    unittest.main()
