# SPDX-License-Identifier: Apache-2.0
"""Read-only Linux thread placement sampler for a separate diagnostic run."""
import argparse
import json
import math
import os
from pathlib import Path
import time

CPU = Path("/sys/devices/system/cpu")
SCX = Path("/sys/kernel/sched_ext")


def read(path):
    try:
        return path.read_text(errors="replace").strip()
    except OSError:
        return None


def field(path, key):
    for line in (read(path) or "").splitlines():
        name, _, value = line.partition(":")
        if name.strip() == key:
            return value.strip()
    return None


def parse_stat(line):
    # The comm field may contain spaces and closing parentheses.
    parts = line.rsplit(")", 1)[1].split()
    return {"state": parts[0], "start_ticks": int(parts[19]), "last_cpu": int(parts[36]),
            "cpu_ticks": int(parts[11]) + int(parts[12])}


def topology():
    result = {}
    for path in CPU.glob("cpu[0-9]*"):
        result[path.name[3:]] = {key: read(path / "topology" / key) for key in
                                 ("physical_package_id", "core_id", "thread_siblings_list")}
    return result


def sample(pid, identity):
    root = Path("/proc") / str(pid)
    leader = read(root / "stat")
    if not leader or parse_stat(leader)["start_ticks"] != identity:
        return []
    rows = []
    for task in (root / "task").glob("[0-9]*"):
        raw = read(task / "stat")
        if not raw:
            continue
        row = parse_stat(raw)
        migrations = field(task / "sched", "se.nr_migrations")
        row.update(pid=pid, tid=int(task.name), comm=read(task / "comm"),
                   allowed=field(task / "status", "Cpus_allowed_list"),
                   migrations=int(migrations) if migrations and migrations.isdigit() else None)
        again = read(task / "stat")
        if again and parse_stat(again)["start_ticks"] == row["start_ticks"]:
            rows.append(row)
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pid", type=int, action="append", required=True)
    parser.add_argument("--seconds", type=float, default=60)
    parser.add_argument("--interval", type=float, default=0.5)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not all(math.isfinite(x) and x > 0 for x in (args.seconds, args.interval)):
        parser.error("seconds and interval must be positive and finite")
    targets = {}
    for pid in args.pid:
        raw = read(Path("/proc") / str(pid) / "stat")
        if not raw:
            parser.error(f"cannot inspect PID {pid}")
        targets[pid] = parse_stat(raw)["start_ticks"]
    devices = Path("/sys/bus/event_source/devices")
    with args.output.open("x", encoding="utf-8") as output:
        def write(**data):
            print(json.dumps(dict(ts_ns=time.time_ns(), **data)), file=output, flush=True)

        write(kind="host", kernel=os.uname().release, topology=topology(),
              p_cpus=read(devices / "cpu_core/cpus"), e_cpus=read(devices / "cpu_atom/cpus"),
              ticks_per_s=os.sysconf("SC_CLK_TCK"), interval_s=args.interval, targets=targets)
        deadline = time.monotonic() + args.seconds
        seen = set()
        while True:
            rows = []
            for pid, start in targets.items():
                rows.extend(sample(pid, start))
            present = {r["pid"] for r in rows}
            seen.update(present)
            cpus = {r["last_cpu"] for r in rows}
            khz = {cpu: read(CPU / f"cpu{cpu}/cpufreq/scaling_cur_freq") for cpu in cpus}
            write(kind="sample", threads=rows, scaling_khz=khz, missing=sorted(targets.keys()-present),
                  state=read(SCX / "state"), ops=read(SCX / "root/ops"))
            delay = deadline - time.monotonic()
            if delay <= 0 or not rows:
                break
            time.sleep(min(args.interval, delay))
        write(kind="end", sampled_pids=sorted(seen), never_sampled=sorted(targets.keys()-seen))
        if targets.keys() - seen:
            raise SystemExit("some requested PIDs were never sampled")


if __name__ == "__main__":
    main()
