# SPDX-License-Identifier: Apache-2.0
"""JsonlObserver handles partial writes, bad lines and file rotation."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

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
            self.assertEqual(first.ts, 2000)
            self.assertIsNone(observer.next_observation())

            with open(path, "ab") as handle:
                handle.write(second[20:])
            last = observer.next_observation()
            self.assertIsNotNone(last)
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
            self.assertEqual(result.ts, 4000)

    def test_rotation_resets_offset(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "observations.jsonl"
            path.write_bytes(line(2000))
            observer = JsonlObserver(path)
            self.assertEqual(observer.next_observation().ts, 2000)

            rotated = Path(tmp) / "observations.jsonl.1"
            os.replace(path, rotated)
            path.write_bytes(line(3000) + line(4000))
            result = observer.next_observation()
            self.assertIsNotNone(result)
            self.assertEqual(result.ts, 4000)

    def test_truncation_resets_offset(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "observations.jsonl"
            path.write_bytes(line(2000) + line(3000))
            observer = JsonlObserver(path)
            self.assertEqual(observer.next_observation().ts, 3000)

            path.write_bytes(line(4000))
            result = observer.next_observation()
            self.assertIsNotNone(result)
            self.assertEqual(result.ts, 4000)


if __name__ == "__main__":
    unittest.main()
