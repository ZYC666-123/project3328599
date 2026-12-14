# SPDX-License-Identifier: Apache-2.0
"""Observation sources: synthetic for L1 demos, JSONL tail for real eBPF data."""

from __future__ import annotations

import json
import os
import random
import time
from pathlib import Path
from typing import Protocol

from .models import Observation


class Observer(Protocol):
    def next_observation(self) -> Observation | None: ...


# (phase, number of 1 s windows)
_PHASE_PLAN = (
    ("idle", 5),
    ("latency", 6),
    ("throughput", 8),
    ("mixed", 5),
    ("idle", 4),
)


class SimulatedObserver:
    """Deterministic synthetic load: idle → latency → throughput → mixed → idle."""

    def __init__(self, start_ts: int | None = None, seed: int = 7):
        self._rng = random.Random(seed)
        self._step = 0
        self._base_ts = start_ts if start_ts is not None else int(time.time() * 1000)

    def _phase(self) -> str:
        cycle = sum(count for _, count in _PHASE_PLAN)
        position = self._step % cycle
        boundary = 0
        for name, count in _PHASE_PLAN:
            boundary += count
            if position < boundary:
                return name
        return "mixed"

    def next_observation(self) -> Observation:
        phase = self._phase()
        ts = self._base_ts + self._step * 1000
        self._step += 1
        rng = self._rng

        if phase == "idle":
            util = rng.uniform(0.04, 0.10)
            nr_running = rng.uniform(0.5, 1.5)
            runq_p99_us = rng.uniform(200, 900)
        elif phase == "latency":
            util = rng.uniform(0.28, 0.45)
            nr_running = rng.uniform(1.5, 3.0)
            runq_p99_us = rng.uniform(3000, 6500)
        elif phase == "throughput":
            util = rng.uniform(0.88, 0.97)
            nr_running = rng.uniform(5.0, 8.0)
            runq_p99_us = rng.uniform(700, 1600)
        else:
            util = rng.uniform(0.50, 0.68)
            nr_running = rng.uniform(3.0, 4.5)
            runq_p99_us = rng.uniform(1000, 1900)

        return Observation(
            ts=ts,
            util=round(util, 3),
            nr_running=round(nr_running, 2),
            runq_p99_us=round(runq_p99_us, 1),
            wakeup_rate=round(400 + util * 1800 + rng.uniform(-50, 50), 1),
            ctx_switch_rate=round(6000 + util * 6000 + rng.uniform(-200, 200), 1),
            psi_cpu_some=round(min(1.0, util * 0.8 + rng.uniform(0, 0.05)), 3),
            psi_io_some=round(rng.uniform(0.02, 0.08), 3),
        )


class JsonlObserver:
    """Tails a 1 Hz JSONL file written by the kernel-side eBPF collector."""

    # A single observation line is a few hundred bytes. Anything larger without
    # a newline is corrupt data and must not grow memory without bound.
    MAX_PARTIAL_BYTES = 1 << 20
    # Only the newest line is returned, so a huge backlog can be skipped instead
    # of parsed window by window.
    MAX_READ_BYTES = 4 << 20
    # A rewrite can keep or grow the file size, so size alone cannot reveal a
    # truncation. Keep the last bytes before the offset as an anchor.
    TRUNCATION_ANCHOR_BYTES = 64

    def __init__(self, path: str | Path):
        self._path = Path(path)
        self._offset = 0
        self._buffer = b""
        self._anchor = b""
        self._prefix = b""
        self._prefix_offset = 0
        self._inode: tuple[int, int] | None = None
        self._missing_polls = 0
        self._read_errors = 0
        self._rotations = 0
        self._truncations = 0
        self._backlog_reads_limited = 0
        self._oversized_partials_dropped = 0
        self._invalid_records = 0
        self._skipped_records = 0

    def diagnostics(self) -> dict:
        return {
            "kind": "jsonl",
            "missing_polls": self._missing_polls,
            "read_errors": self._read_errors,
            "rotations": self._rotations,
            "truncations": self._truncations,
            "backlog_reads_limited": self._backlog_reads_limited,
            "oversized_partials_dropped": self._oversized_partials_dropped,
            "invalid_records": self._invalid_records,
            "skipped_records": self._skipped_records,
        }

    def next_observation(self) -> Observation | None:
        try:
            return self._poll()
        except OSError:
            # Rotation can remove the file between exists() and open(); skip the
            # window and retry from the start on the next call.
            self._read_errors += 1
            self._inode = None
            self._reset_read_state()
            return None

    def _reset_read_state(self) -> None:
        self._offset = 0
        self._buffer = b""
        self._anchor = b""
        self._prefix = b""
        self._prefix_offset = 0

    def _poll(self) -> Observation | None:
        if not self._path.exists():
            self._missing_polls += 1
            self._inode = None
            self._reset_read_state()
            return None
        with open(self._path, "rb") as handle:
            stat = os.fstat(handle.fileno())
            inode = (stat.st_dev, stat.st_ino)
            if inode != self._inode:
                # The collector rotated or recreated the file; start over.
                if self._inode is not None:
                    self._rotations += 1
                self._inode = inode
                self._reset_read_state()
            size = stat.st_size
            if size < self._offset:
                self._truncations += 1
                self._reset_read_state()
            anchors = []
            if self._prefix:
                anchors.append((self._prefix_offset, self._prefix))
            if self._offset and self._anchor:
                anchors.append(
                    (max(0, self._offset - len(self._anchor)), self._anchor)
                )
            rewritten = False
            for position, expected in anchors:
                handle.seek(position)
                if handle.read(len(expected)) != expected:
                    rewritten = True
                    break
            if rewritten:
                self._truncations += 1
                self._reset_read_state()
            start = self._offset
            if size - start > self.MAX_READ_BYTES:
                self._backlog_reads_limited += 1
                start = size - self.MAX_READ_BYTES
                self._buffer = b""
            handle.seek(start)
            chunk = handle.read(size - start)
            self._offset = start + len(chunk)
            if chunk:
                if not self._prefix:
                    self._prefix = chunk[: self.TRUNCATION_ANCHOR_BYTES]
                    self._prefix_offset = start
                self._anchor = chunk[-self.TRUNCATION_ANCHOR_BYTES :]
        if not chunk:
            return None
        self._buffer += chunk
        lines = self._buffer.split(b"\n")
        self._buffer = lines.pop()
        if len(self._buffer) > self.MAX_PARTIAL_BYTES:
            if self._buffer:
                self._oversized_partials_dropped += 1
            self._buffer = b""
        for index in range(len(lines) - 1, -1, -1):
            line = lines[index]
            if not line.strip():
                continue
            try:
                observation = Observation.from_dict(json.loads(line))
            except (TypeError, ValueError, OverflowError, json.JSONDecodeError, KeyError):
                self._invalid_records += 1
                continue
            self._skipped_records += sum(
                1 for older in lines[:index] if older.strip()
            )
            return observation
        return None


def observer_from_spec(kind: str, path: str | None = None, seed: int = 7) -> Observer:
    if kind == "simulated":
        return SimulatedObserver(seed=seed)
    if kind == "jsonl":
        if not path:
            raise ValueError("jsonl observer requires a path")
        return JsonlObserver(path)
    raise ValueError(f"unknown observer kind: {kind}")
