# SPDX-License-Identifier: Apache-2.0
"""Join workload measurements to Observer windows. No third-party dependencies."""
import argparse
from datetime import datetime
from collections import defaultdict, deque
import json
import math
from pathlib import Path
import re
import sys

RATE = re.compile(r"(GET|SET): rps=([\d.]+) ")
FINAL = re.compile(r"(GET|SET): ([\d.]+) requests per second, p50=([\d.]+) msec")


def row(op, end, width, source, **fields):
    return dict(schema="ace.workload.v1", operation=op, ts=end, window_ms=width,
                source=source, decision_eligible=fields.pop("decision_eligible", False), **fields)


def redis_events(chunks):
    buf = ""
    last = 0
    for chunk in chunks:
        ts = chunk["received_ns"] // 1000000
        if ts < last:
            raise ValueError("non-monotonic redis clock")
        last = ts
        parts = re.split(r"[\r\n]", buf + chunk["text"])
        buf = parts.pop()
        for part in parts:
            match = RATE.search(part)
            if match:
                yield ts, match[1], float(match[2]), None
            match = FINAL.search(part)
            if match:
                yield ts, match[1], float(match[2]), round(float(match[3]) * 1000, 3)
    if buf.strip():
        raise ValueError("incomplete redis log")


def redis_windows(windows, chunks):
    # Approximate intervals bounded by consecutive client progress receipts.
    events = iter(redis_events(chunks))
    spans = deque()
    prev = None
    for end, width in windows:
        while not prev or prev[0] < end:
            event = next(events, None)
            if event is None:
                break
            ts, op, rate, p50 = event
            if p50 is not None:
                yield row(op, ts, None, "redis_summary", scope="operation", estimated=False,
                          throughput_req_s=rate, latency_p50_us=p50, latency_p99_us=None)
            elif (prev and prev[1] == op and prev[3] is None
                  and 0 < ts - prev[0] <= 500 and ts > end - width):
                spans.append((prev[0], ts, op, rate))
            prev = event
        while spans and spans[0][1] <= end - width:
            spans.popleft()
        weights = defaultdict(float)
        duration = 0
        for left, right, op, rate in spans:
            overlap = min(end, right) - max(end - width, left)
            if overlap > 0:
                weights[op] += overlap * rate
                duration += overlap
        if len(weights) == 1 and duration == width:
            op, total = next(iter(weights.items()))
            yield row(op, end, width, "redis_progress", scope="window", estimated=True,
                      throughput_req_s=round(total / duration, 3),
                      latency_p50_us=None, latency_p99_us=None)
    for ts, op, rate, p50 in events:
        if p50 is not None:
            yield row(op, ts, None, "redis_summary", scope="operation", estimated=False,
                      throughput_req_s=rate, latency_p50_us=p50, latency_p99_us=None)


def request_windows(windows, samples):
    """One completion per input record. The input must cover all requests."""
    events = iter(samples)
    event = next(events, None)
    previous = -1
    for end, width in windows:
        groups = defaultdict(list)
        while event is not None and event["completed_ns"] <= end * 1000000:
            ts = event["completed_ns"]
            op, value = event["operation"], event["latency_us"]
            if (type(ts) is not int or ts < previous or op not in ("GET", "SET", "HTTP")
                    or type(value) not in (int, float) or not math.isfinite(value) or value < 0):
                raise ValueError("invalid or unordered request sample")
            if ts > (end - width) * 1000000:
                groups[op].append(value)
            previous = ts
            event = next(events, None)
        for op, values in groups.items():
            p50, p99 = percentiles(values)
            n = len(values)
            yield row(op, end, width, "client_completions", scope="window", estimated=False,
                      requests=n, throughput_req_s=n * 1000 / width,
                      latency_p50_us=p50, latency_p99_us=p99)


def percentiles(values):
    values.sort()
    n = len(values)
    return values[(n - 1) // 2], values[n - 1 - n // 100]


def integer(value, minimum=0):
    return type(value) is int and value >= minimum


def verified_windows(windows, records):
    """One operation per stream. A client watermark closes each complete window."""
    events = iter(records)
    header = next(events, {})
    op = header.get("operation")
    start = header.get("start_ns")
    run = header.get("run_id")
    series = header.get("series_id")
    if (header.get("type") != "start" or op not in ("GET", "SET", "HTTP")
            or not isinstance(series, str) or not series.strip()
            or not isinstance(run, str) or not run.strip() or not integer(start)):
        raise ValueError("invalid request stream header")
    previous = start
    sealed = start
    count = 0
    for end, width in windows:
        left, right = (end - width) * 1000000, end * 1000000
        if right <= start:
            continue
        values = []
        errors = 0
        for event in events:
            if event.get("type") == "close":
                if (event.get("ts") != end or not integer(event.get("ts"))
                        or not integer(event.get("completed")) or event["completed"] != count
                        or not integer(event.get("dropped")) or event["dropped"] != 0):
                    raise ValueError("incomplete or misaligned request window")
                previous = sealed = right
                break
            ts, latency = event.get("completed_ns"), event.get("latency_us")
            if (event.get("type") != "request" or not integer(ts) or not previous <= ts <= right
                    or ts <= sealed
                    or not integer(event.get("seq"), 1) or event["seq"] != count + 1
                    or type(event.get("ok")) is not bool
                    or event.get("operation", op) != op):
                raise ValueError("invalid request sequence, timestamp or operation")
            if event["ok"] and (type(latency) not in (int, float)
                                or not math.isfinite(latency) or latency < 0):
                raise ValueError("missing or invalid successful request latency")
            previous = ts
            count += 1
            if ts > left:
                if event["ok"]:
                    values.append(latency)
                else:
                    errors += 1
        else:
            raise ValueError("missing final window close")
        n = len(values)
        p50, p99 = percentiles(values) if n else (None, None)
        reasons = []
        if start > left:
            reasons.append("partial_start")
        if errors:
            reasons.append("request_errors")
        if n < 100:
            reasons.append("fewer_than_100_successes")
        yield row(op, end, width, "verified_completions", scope="window",
                  run_id=run, series_id=series, estimated=False, requests=n, errors=errors,
                  throughput_req_s=n * 1000 / width, latency_p50_us=p50,
                  latency_p99_us=p99, decision_eligible=not reasons, reasons=reasons)
    if next(events, None) is not None:
        raise ValueError("data beyond observation range")


def build_result(data, build_id):
    """Consume a successful eval/workloads/_emit.py result, not the CLI duration."""
    m = data.get("metrics") or {}
    duration = m.get("duration_s")
    if (data.get("workload") != "throughput" or data.get("mode") != "real"
            or data.get("measured") is not True or not build_id.strip()
            or type(duration) not in (int, float) or not math.isfinite(duration) or duration <= 0
            or not integer(m.get("jobs"), 1) or not integer(m.get("cpuset_cores"), 1)
            or not data.get("cpuset") or not data.get("profile")):
        raise ValueError("expected a measured, pinned, successful build")
    finished = datetime.fromisoformat(data["finished_at"])
    if finished.utcoffset() is None:
        raise ValueError("finished_at must have a timezone")
    return row("BUILD", int(finished.timestamp() * 1000), None, "make",
               scope="run", estimated=False, decision_eligible=True,
               build_id=build_id, jobs=m["jobs"], cpuset=data["cpuset"],
               cpuset_cores=m["cpuset_cores"], profile=data["profile"],
               baseline=data.get("baseline"), rep=data.get("rep"),
               build_duration_s=duration, builds_per_s=1 / duration)


def gain(reference, candidate, field):
    """Positive is better. Caller must match environment and exposure to a policy."""
    if field not in ("throughput_req_s", "latency_p99_us", "latency_p50_us", "builds_per_s"):
        raise ValueError("unsupported reward metric")
    keys = ["schema", "operation", "scope", "source"]
    if field == "builds_per_s":
        keys.extend(["build_id", "jobs", "cpuset", "cpuset_cores", "profile"])
        expected = ("make", "run")
        operations = ("BUILD",)
    else:
        keys.append("series_id")
        expected = ("verified_completions", "window")
        operations = ("GET", "SET", "HTTP")
    if (reference.get("schema") != "ace.workload.v1"
            or reference.get("operation") not in operations
            or (reference.get("source"), reference.get("scope")) != expected):
        raise ValueError("invalid source for field")
    if any(reference.get(k) is None or reference[k] != candidate.get(k) for k in keys):
        raise ValueError("incomparable results")
    for record in (reference, candidate):
        value = record.get(field)
        if (record.get("decision_eligible") is not True or record.get("estimated") is not False
                or type(value) not in (int, float) or not math.isfinite(value) or value <= 0):
            raise ValueError("ineligible result or invalid denominator")
    delta = candidate[field] / reference[field] - 1
    return -delta if field.startswith("latency_") else delta


def http_summary(text, end, width):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "eval/workloads"))
    from run_latency import parse_wrk2
    metrics = parse_wrk2(text)
    rate = re.search(r"Requests/sec:\s*([\d.]+)", text)
    if not rate or metrics["p99_us"] is None or metrics["p50_us"] is None or width <= 0:
        raise ValueError("need full wrk2 --latency output and measured duration")
    return row("HTTP", end, width, "wrk2_summary", scope="run", estimated=False,
               throughput_req_s=float(rate[1]), latency_p50_us=metrics["p50_us"],
               latency_p99_us=metrics["p99_us"], requests=metrics["requests"],
               non2xx=metrics["non2xx"], timeouts=metrics["socket_timeout_count"])


def bounds(records):
    prev = 0
    for rec in records:
        ts, width = rec["ts"], rec["window_ms"]
        if type(ts) is not int or type(width) is not int or width <= 0 or ts <= prev:
            raise ValueError("invalid observation clock")
        # Window duration is rounded to ms; clip a 1 ms overlap, reject larger ones.
        if ts - width < prev - 1:
            raise ValueError("overlapping windows")
        yield ts, min(width, ts - prev)
        prev = ts


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("kind", choices=["redis", "requests", "verified", "wrk2", "build"])
    p.add_argument("data", type=Path)
    p.add_argument("--observations", type=Path)
    p.add_argument("--end-ms", type=int)
    p.add_argument("--duration-ms", type=int)
    p.add_argument("--build-id", help="fixed source + toolchain + build settings fingerprint")
    args = p.parse_args()
    with args.data.open(encoding="utf8") as data:
        if args.kind == "build":
            if not args.build_id:
                p.error("supply --build-id")
            print(json.dumps(build_result(json.load(data), args.build_id), allow_nan=False))
            return
        if args.kind == "wrk2":
            if not args.end_ms or not args.duration_ms:
                p.error("supply --end-ms and --duration-ms")
            print(json.dumps(http_summary(data.read(), args.end_ms, args.duration_ms)))
            return
        if not args.observations:
            p.error("supply --observations")
        with args.observations.open(encoding="utf8") as observations:
            join = {"redis": redis_windows, "requests": request_windows, "verified": verified_windows}[args.kind]
            for metric in join(bounds(map(json.loads, observations)), map(json.loads, data)):
                print(json.dumps(metric, allow_nan=False), flush=True)


if __name__ == "__main__":
    main()
