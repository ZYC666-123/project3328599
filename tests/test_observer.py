# SPDX-License-Identifier: Apache-2.0
"""JsonlObserver handles partial writes, bad lines and file rotation."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent.models import Observation
from agent.observer import JsonlObserver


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


class TestJsonlObserver(unittest.TestCase):
    def test_missing_file_returns_none(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            observer = JsonlObserver(Path(tmp) / "missing.jsonl")
            self.assertIsNone(observer.next_observation())

    def test_partial_line_waits_for_newline(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "observations.jsonl"
            second = line(3000)
            path.write_bytes(line(2000) + second[:20])
            observer = JsonlObserver(path)

            first = observer.next_observation()
            self.assertIsNotNone(first)
            assert first is not None
            self.assertEqual(first.ts, 2000)
            self.assertIsNone(observer.next_observation())

            with open(path, "ab") as handle:
                handle.write(second[20:])
            last = observer.next_observation()
            self.assertIsNotNone(last)
            assert last is not None
            self.assertEqual(last.ts, 3000)

    def test_bad_lines_are_skipped(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "observations.jsonl"
            path.write_bytes(
                b"not-json\n"
                b"[1, 2]\n"
                b"123\n"
                b"null\n"
                b'{"ts": 1}\n'
                + line(4000)
            )
            observer = JsonlObserver(path)
            result = observer.next_observation()
            self.assertIsNotNone(result)
            assert result is not None
            self.assertEqual(result.ts, 4000)
            diagnostics = observer.diagnostics()
            self.assertEqual(diagnostics["kind"], "jsonl")
            self.assertEqual(diagnostics["invalid_records"], 0)
            self.assertEqual(diagnostics["skipped_records"], 5)

    def test_missing_fields_in_latest_line_are_invalid(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "observations.jsonl"
            path.write_bytes(line(2000) + b'{"ts": 3000}\n')
            observer = JsonlObserver(path)

            result = observer.next_observation()

            self.assertIsNotNone(result)
            assert result is not None
            self.assertEqual(result.ts, 2000)
            diagnostics = observer.diagnostics()
            self.assertEqual(diagnostics["invalid_records"], 1)
            self.assertEqual(diagnostics["skipped_records"], 0)

    def test_backlog_and_newer_bad_lines_are_counted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "observations.jsonl"
            path.write_bytes(b"".join(line(ts) for ts in range(1, 4)) + b"bad\n")
            observer = JsonlObserver(path)

            result = observer.next_observation()

            self.assertIsNotNone(result)
            assert result is not None
            self.assertEqual(result.ts, 3)
            diagnostics = observer.diagnostics()
            self.assertEqual(diagnostics["invalid_records"], 1)
            self.assertEqual(diagnostics["skipped_records"], 2)

    def test_rotation_and_truncation_are_counted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "observations.jsonl"
            path.write_bytes(line(2000))
            observer = JsonlObserver(path)
            observer.next_observation()

            rotated = Path(tmp) / "observations.jsonl.1"
            os.replace(path, rotated)
            path.write_bytes(line(3000))
            observer.next_observation()

            path.write_bytes(line(7))
            observer.next_observation()

            diagnostics = observer.diagnostics()
            self.assertEqual(diagnostics["rotations"], 1)
            self.assertEqual(diagnostics["truncations"], 1)

    def test_rotation_resets_offset(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "observations.jsonl"
            path.write_bytes(line(2000))
            observer = JsonlObserver(path)
            first = observer.next_observation()
            assert first is not None
            self.assertEqual(first.ts, 2000)

            rotated = Path(tmp) / "observations.jsonl.1"
            os.replace(path, rotated)
            path.write_bytes(line(3000) + line(4000))
            result = observer.next_observation()
            self.assertIsNotNone(result)
            assert result is not None
            self.assertEqual(result.ts, 4000)

    def test_truncation_resets_offset(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "observations.jsonl"
            path.write_bytes(line(2000) + line(3000))
            observer = JsonlObserver(path)
            first = observer.next_observation()
            assert first is not None
            self.assertEqual(first.ts, 3000)

            path.write_bytes(line(4000))
            result = observer.next_observation()
            self.assertIsNotNone(result)
            assert result is not None
            self.assertEqual(result.ts, 4000)

    def test_same_size_rewrite_is_detected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "observations.jsonl"
            path.write_bytes(line(2000))
            observer = JsonlObserver(path)
            first = observer.next_observation()
            assert first is not None
            self.assertEqual(first.ts, 2000)

            replacement = line(3000)
            self.assertEqual(len(replacement), len(line(2000)))
            path.write_bytes(replacement)
            result = observer.next_observation()

            self.assertIsNotNone(result)
            assert result is not None
            self.assertEqual(result.ts, 3000)
            self.assertEqual(observer.diagnostics()["truncations"], 1)

    def test_larger_rewrite_does_not_skip_new_records(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "observations.jsonl"
            path.write_bytes(line(2000))
            observer = JsonlObserver(path)
            first = observer.next_observation()
            assert first is not None
            self.assertEqual(first.ts, 2000)

            path.write_bytes(line(3000) + line(4000))
            result = observer.next_observation()

            self.assertIsNotNone(result)
            assert result is not None
            self.assertEqual(result.ts, 4000)
            self.assertEqual(observer.diagnostics()["truncations"], 1)

    def test_non_finite_records_are_invalid_not_fatal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "observations.jsonl"
            bad_ts = json.loads(line(2000))
            bad_ts["ts"] = float("inf")
            path.write_text(json.dumps(bad_ts) + "\n", encoding="utf-8")
            observer = JsonlObserver(path)

            self.assertIsNone(observer.next_observation())
            self.assertEqual(observer.diagnostics()["invalid_records"], 1)

            bad_util = json.loads(line(3000))
            bad_util["util"] = float("nan")
            path.write_text(json.dumps(bad_util) + "\n", encoding="utf-8")
            observer = JsonlObserver(path)

            self.assertIsNone(observer.next_observation())
            self.assertEqual(observer.diagnostics()["invalid_records"], 1)

    def test_observation_rejects_non_finite_metric(self) -> None:
        with self.assertRaises(ValueError):
            Observation(ts=1, util=float("nan"))
        with self.assertRaises(ValueError):
            Observation(ts=1, nr_running=float("inf"))


class TestJsonlObserverBackpressure(unittest.TestCase):
    def test_directory_path_is_not_fatal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            observer = JsonlObserver(Path(tmp))
            self.assertIsNone(observer.next_observation())

    def test_oversized_partial_line_is_dropped(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "observations.jsonl"
            path.write_bytes(b"x" * (JsonlObserver.MAX_PARTIAL_BYTES + 1024))
            observer = JsonlObserver(path)

            self.assertIsNone(observer.next_observation())
            self.assertLessEqual(len(observer._buffer), JsonlObserver.MAX_PARTIAL_BYTES)

            with open(path, "ab") as handle:
                handle.write(b"\n" + line(5000))
            result = observer.next_observation()
            self.assertIsNotNone(result)
            assert result is not None
            self.assertEqual(result.ts, 5000)

    def test_backlog_only_decodes_latest_line(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "observations.jsonl"
            path.write_bytes(b"".join(line(ts) for ts in range(1, 501)))
            observer = JsonlObserver(path)
            decoded: list[int] = []
            real_from_dict = Observation.from_dict

            class CountingObservation:
                @classmethod
                def from_dict(cls, data: dict) -> Observation:
                    decoded.append(data["ts"])
                    return real_from_dict(data)

            with mock.patch("agent.observer.Observation", CountingObservation):
                result = observer.next_observation()

            self.assertIsNotNone(result)
            assert result is not None
            self.assertEqual(result.ts, 500)
            self.assertEqual(decoded, [500])

    def test_large_backlog_reads_only_the_tail(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "observations.jsonl"
            path.write_bytes(b"".join(line(ts) for ts in range(1, 101)))
            observer = JsonlObserver(path)
            with mock.patch.object(JsonlObserver, "MAX_READ_BYTES", 200):
                result = observer.next_observation()
            self.assertIsNotNone(result)
            assert result is not None
            self.assertEqual(result.ts, 100)


if __name__ == "__main__":
    unittest.main()
