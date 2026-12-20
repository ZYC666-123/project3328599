# SPDX-License-Identifier: Apache-2.0
"""Sidecar for a single, non-formal Linux A or B diagnostic, Python 3.8+."""
import argparse
import json
from pathlib import Path
import subprocess
import time
import threading

from cpu_placement import CPU, SCX, parse_stat, read, sample

NAMES = {"redis-server", "redis-benchmark", "sysbench"}


def cpus():
    result = {}
    for line in Path("/proc/stat").read_text().splitlines():
        key, *values = line.split()
        if key.startswith("cpu") and key[3:].isdigit():
            ticks = list(map(int, values[:8]))  # guest already included
            result[key[3:]] = (sum(ticks), ticks[3], ticks[4], sum(ticks[5:7]))
    return result


def utilization(prev, now):
    result = {}
    for cpu, counters in now.items():
        result[cpu] = None
        if cpu in prev:
            total, idle, wait, irq = [x-y for x, y in zip(counters, prev[cpu])]
            if total > 0 and min(idle, wait, irq, total-idle-wait) >= 0:
                result[cpu] = {"busy_pct": round(100*(total-idle-wait)/total, 2),
                               "irq_pct": round(100*irq/total, 2)}
    return result


def tasks():
    for p in Path("/proc").glob("[0-9]*"):
        name = read(p / "comm")
        if name not in NAMES:
            continue
        raw = read(p / "stat")
        if not raw:
            continue
        for row in sample(int(p.name), parse_stat(raw)["start_ticks"]):
            task = p / "task" / str(row["tid"])
            stats = (read(task / "schedstat") or "").split()
            again = read(task / "stat")
            if again and parse_stat(again)["start_ticks"] == row["start_ticks"]:
                row.update(process=name, schedstat=list(map(int, stats[:3]))
                           if len(stats) >= 3 else None)
                yield row


def deltas(old, row, elapsed):
    if not old or not old["schedstat"] or not row["schedstat"] or elapsed <= 0:
        return {}
    run, wait, slices = [x-y for x, y in zip(row["schedstat"], old["schedstat"])]
    if min(run, wait, slices) < 0:
        return {}
    return dict(run_pct=round(100*run/elapsed, 2), wait_ms=wait/1e6, slices=slices)


def rusty(state, ops):
    return state == "enabled" and ops in ("rusty", "scx_rusty")


def stamp(stream, log):
    with stream:
        for line in stream:
            print(time.time_ns(), line.rstrip(), file=log, flush=True)


def collect(args, output, log):
    before, previous = {}, {}
    start = last = time.monotonic_ns()
    monitor = None
    attempted = False
    print(json.dumps(dict(formal=False, baseline=args.baseline, start_ns=time.time_ns(),
                          siblings_11=read(CPU / "cpu11/topology/thread_siblings_list"),
                          schedstats=read(Path("/proc/sys/kernel/sched_schedstats")))),
          file=output, flush=True)
    try:
        while True:
            now = time.monotonic_ns()
            state, ops = read(SCX / "state"), read(SCX / "root/ops")
            active = rusty(state, ops)
            if active and args.monitor and not attempted:
                attempted = True
                try:
                    monitor = subprocess.Popen([args.monitor, "--monitor", "1"],
                                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                               text=True, errors="replace")
                    reader = threading.Thread(target=stamp, args=(monitor.stdout, log), daemon=True)
                    reader.start()
                except OSError as exc:
                    print(exc, file=log, flush=True)
            if monitor and not active:
                break
            current = cpus()
            rows = {}
            for row in tasks():
                key = row["pid"], row["tid"], row["start_ticks"]
                row.update(deltas(previous.get(key), row, now-last))
                rows[key] = row
            print(json.dumps(dict(ts_ns=time.time_ns(), interval_ns=now-last, state=state,
                                  ops=ops, per_cpu=utilization(before, current),
                                  threads=list(rows.values()),
                                  monitor_rc=monitor.poll() if monitor else None,
                                  cpu11_khz=read(CPU / "cpu11/cpufreq/scaling_cur_freq"))),
                  file=output, flush=True)
            before, previous, last = current, rows, now
            if now-start >= args.seconds*10**9:
                break
            time.sleep(max(0, 0.5-(time.monotonic_ns()-now)/1e9))
    finally:
        if monitor and monitor.poll() is None:
            monitor.terminate()
            try:
                monitor.wait(timeout=2)
            except subprocess.TimeoutExpired:
                monitor.kill()
                monitor.wait()
        if monitor:
            reader.join(timeout=2)
        print(json.dumps(dict(end_ns=time.time_ns(), attempted=attempted,
                              monitor_rc=monitor.poll() if monitor else None,
                              final_state=read(SCX / "state"))), file=output)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("baseline", choices=["a", "b"])
    p.add_argument("out", type=Path)
    p.add_argument("--seconds", type=int, default=240)
    p.add_argument("--monitor", type=Path, help="trusted absolute scx_rusty path (B only)")
    args = p.parse_args()
    if args.seconds < 1:
        p.error("positive seconds required")
    if args.monitor:
        if args.baseline != "b" or not args.monitor.is_absolute():
            p.error("monitor requires B and an absolute path")
        help_text = subprocess.check_output([args.monitor, "--help"], timeout=5,
                                            stderr=subprocess.STDOUT)
        if b"--monitor" not in help_text:
            p.error("binary lacks --monitor; omit --monitor for proc-only collection")
    args.out.mkdir(mode=0o700)
    with (args.out / "window.jsonl").open("x") as output, (args.out / "rusty.log").open("x") as log:
        collect(args, output, log)


if __name__ == "__main__":
    main()
