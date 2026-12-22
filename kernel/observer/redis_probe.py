# SPDX-License-Identifier: Apache-2.0
"""Local, single-connection Redis diagnostic. Not comparable to redis-benchmark."""
import argparse
from array import array
import json
from pathlib import Path
import socket
import time
import uuid

from workload_metrics import bounds, verified_windows


def measure(client, responses, command, expected):
    started = time.monotonic_ns()
    client.sendall(command)
    reply = responses.read(len(expected))
    elapsed = time.monotonic_ns() - started
    if reply != expected:
        raise RuntimeError("unexpected Redis reply; discard this trial")
    return time.time_ns(), elapsed / 1000


def capture(observations, request, op, run_id, windows, raw, series):
    """Buffer timings only during the trial. Serialize after the last boundary."""
    start = latest = time.time_ns()
    stamps, durations = array("Q"), array("d")
    selected = []
    line = ""
    deadline = time.monotonic() + 5
    while len(selected) < windows:
        ts, latency = request()
        if ts < latest or ts <= start:
            raise ValueError("invalid wall clock")
        latest = ts
        stamps.append(ts)
        durations.append(latency)
        if len(stamps) > 2_000_000:
            raise RuntimeError("capture limit exceeded; shorten trial")
        if time.monotonic() > deadline:
            raise TimeoutError("Observer stalled")
        if len(stamps) % 128:
            continue
        if not line.endswith("\n"):
            line += observations.readline()
        if not line.endswith("\n"):
            continue
        obs = json.loads(line)
        end, _ = next(bounds([obs]))
        if end * 1000000 > latest:
            continue
        line = ""
        if end * 1000000 > start:
            selected.append(obs)
            deadline = time.monotonic() + 5

    def emit(**event):
        raw.write(json.dumps(event, allow_nan=False) + "\n")

    emit(type="start", operation=op, run_id=run_id, start_ns=start,
         series_id="loopback-serial-v1/" + series)
    total = 0
    for end, _ in bounds(selected):
        while total < len(stamps) and stamps[total] <= end * 1000000:
            emit(type="request", seq=total + 1, completed_ns=stamps[total],
                 latency_us=durations[total], ok=True)
            total += 1
        emit(type="close", ts=end, completed=total, dropped=0)
    return selected


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("GET", "SET"))
    parser.add_argument("--port", required=True, type=int)
    parser.add_argument("--observations", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--windows", type=int, default=10)
    parser.add_argument("--series-id", required=True, help="fixed workload and machine fingerprint")
    args = parser.parse_args()
    if not args.series_id.strip():
        parser.error("empty series id")
    if args.windows < 2 or not 1 <= args.port <= 65535:
        parser.error("need at least two windows and a valid local test port")
    args.output.mkdir(mode=0o700)
    run = uuid.uuid4().hex
    key = b"ace:trial:" + run.encode()
    setup = b"SET " + key + b" x EX " + str(args.windows * 10 + 60).encode() + b"\r\n"
    cmd, expected = (setup, b"+OK\r\n") if args.operation == "SET" else (
        b"GET " + key + b"\r\n", b"$1\r\nx\r\n")
    with (socket.create_connection(("127.0.0.1", args.port), timeout=2) as client,
          client.makefile("rb") as replies,
          args.observations.open(encoding="utf8") as observations,
          (args.output / "requests.jsonl").open("x", encoding="utf8") as raw,
          (args.output / "observations.jsonl").open("x", encoding="utf8") as selected):
        client.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        measure(client, replies, setup, b"+OK\r\n")
        observations.seek(0, 2)
        for obs in capture(observations, lambda: measure(client, replies, cmd, expected),
                              args.operation, run, args.windows, raw, args.series_id):
            selected.write(json.dumps(obs) + "\n")
    with ((args.output / "requests.jsonl").open(encoding="utf8") as data,
          (args.output / "observations.jsonl").open(encoding="utf8") as selected):
        for metric in verified_windows(bounds(map(json.loads, selected)), map(json.loads, data)):
            print(json.dumps(metric), flush=True)


if __name__ == "__main__":
    main()
