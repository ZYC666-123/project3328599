# SPDX-License-Identifier: Apache-2.0
"""Read-only companion to CPU placement sampling. No workload or policy changes."""
import argparse
from collections import Counter
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from cpu_placement import read


def weight(pid):
    for line in (read(Path(f"/proc/{pid}/cgroup")) or "").splitlines():
        if line.startswith("0::/"):
            group = line[3:]
            if ".." not in Path(group).parts:
                base = Path("/sys/fs/cgroup") / group.lstrip("/")
                return {"group": group, "cpu.weight": read(base / "cpu.weight"),
                        "cpuset": read(base / "cpuset.cpus.effective")}
    return None


def summarize(lines):
    host = json.loads(next(lines))
    if host["kind"] != "host":
        raise ValueError("missing host header")
    threads = {}
    counts = Counter()
    missing = Counter()
    prev = {}
    end = None
    for line in lines:
        rec = json.loads(line)
        if rec["kind"] == "end":
            end = rec
            break
        if rec["kind"] != "sample":
            raise ValueError("unexpected record")
        label = "{}/{}".format(rec["state"] or "unknown", rec["ops"] or "-")
        counts[label] += 1
        missing.update(rec["missing"])
        current = {}
        for t in rec["threads"]:
            key = (t["pid"], t["tid"], t["start_ticks"])
            current[key] = (label, t)
            row = threads.setdefault((label, *key), dict(
                policy_sample=label, pid=t["pid"], tid=t["tid"], start_ticks=t["start_ticks"],
                comm=t["comm"], allowed=set(), active_last_cpu=Counter(), ticks=0,
                intervals=0, migration_intervals=0, migrations=None, khz_min=None,
                khz_max=None, frequency_samples=0))
            row["allowed"].add(t["allowed"] or "unknown")
            before = prev.get(key)
            if not before or before[0] != label:
                continue
            old = before[1]
            row["intervals"] += 1
            m, n = old["migrations"], t["migrations"]
            if m is not None and n is not None and n >= m:
                row["migration_intervals"] += 1
                row["migrations"] = (row["migrations"] or 0) + n - m
            delta = t["cpu_ticks"] - old["cpu_ticks"]
            if delta > 0:
                row["ticks"] += delta
                cpu = str(t["last_cpu"])
                row["active_last_cpu"][cpu] += 1
                speed = rec["scaling_khz"].get(cpu)
                if str(speed).isdigit():
                    row["frequency_samples"] += 1
                    for k, fn in (("khz_min", min), ("khz_max", max)):
                        row[k] = fn(row[k] if row[k] is not None else int(speed), int(speed))
        prev = current
    if not end or not counts:
        raise ValueError("incomplete capture")
    for row in threads.values():
        row["allowed"] = sorted(row["allowed"])
    return dict(host=host, samples=counts, missing_samples=missing,
                never_sampled=end["never_sampled"], threads=list(threads.values()))


def capture(pids, seconds, out):
    out.mkdir(mode=0o700)
    raw = out / "cpu.jsonl"
    weights = {pid: weight(pid) for pid in pids}
    cmd = [sys.executable, str(Path(__file__).with_name("cpu_placement.py")),
           "--seconds", str(seconds), "--output", str(raw)]
    for pid in pids:
        cmd.extend(["--pid", str(pid)])
    subprocess.run(cmd, check=True)
    with raw.open() as stream:
        result = summarize(stream)
    result["cgroup_before"] = weights
    with (out / "summary.json").open("x") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pid", type=int, action="append")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--seconds", type=float, default=90)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    if args.check:
        with tempfile.TemporaryDirectory() as tmp:
            data = capture([os.getpid()], 0.6, Path(tmp) / "check")
            if not any(t["intervals"] for t in data["threads"]):
                raise SystemExit("insufficient thread samples")
            print("proc sampler OK; SCX samples:", dict(data["samples"]))
            print("cgroup snapshot:", data["cgroup_before"])
        return
    if not args.pid or not args.out:
        parser.error("provide --pid and a fresh --out directory")
    result = capture(args.pid, args.seconds, args.out)
    print(args.out, dict(result["samples"]), "missing:", dict(result["missing_samples"]))


if __name__ == "__main__":
    main()
