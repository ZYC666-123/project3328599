#!/usr/bin/env python3
"""环境指纹、原始数据合并与汇总（骨架 v0.1）。

子命令:
  fingerprint  采集本机内核 / 发行版 / BTF / sched_ext 状态 -> env-fingerprint.json
  merge         把一轮内三个 workload 的 parts 合成 raw/rep-N.json
  summary       跨轮次聚合 median / IQR -> summary.json

骨架模式下所有输入 measured=false, 汇总结果 status=placeholder, 不进入报告。
"""

import argparse
import glob
import json
import os
import platform
import subprocess
import sys


def read_json(path):
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def write_json(path, data):
    out_dir = os.path.dirname(os.path.abspath(path))
    if out_dir and not os.path.isdir(out_dir):
        os.makedirs(out_dir)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2, sort_keys=True)
        fh.write("\n")


def probe(cmd):
    try:
        out = subprocess.check_output(cmd, stderr=subprocess.STDOUT, shell=False)
        return out.decode("utf-8", "replace").strip()
    except Exception:
        return None


def percentile(values, p):
    """线性插值分位数, 兼容 Python 3.6 (不依赖 statistics.quantiles)."""
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return float(ordered[0])
    k = (len(ordered) - 1) * p
    lo = int(k)
    hi = min(lo + 1, len(ordered) - 1)
    frac = k - lo
    return float(ordered[lo] + (ordered[hi] - ordered[lo]) * frac)


def iqr(values):
    q1 = percentile(values, 0.25)
    q3 = percentile(values, 0.75)
    if q1 is None or q3 is None:
        return None
    return q3 - q1


def median(values):
    return percentile(values, 0.5)


def cmd_fingerprint(args):
    kernel = platform.release()
    distro = None
    try:
        with open("/etc/os-release", "r", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("PRETTY_NAME="):
                    distro = line.split("=", 1)[1].strip().strip('"')
    except Exception:
        pass

    btf = os.path.exists("/sys/kernel/btf/vmlinux")
    scx_state_path = "/sys/kernel/sched_ext/state"
    scx_state = None
    if os.path.exists(scx_state_path):
        try:
            with open(scx_state_path, "r", encoding="utf-8") as fh:
                scx_state = fh.read().strip()
        except Exception:
            scx_state = "unreadable"

    governor = None
    gov_path = "/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor"
    if os.path.exists(gov_path):
        try:
            with open(gov_path, "r", encoding="utf-8") as fh:
                governor = fh.read().strip()
        except Exception:
            pass

    data = {
        "schema_version": "0.1",
        "kernel": kernel,
        "distro": distro,
        "arch": platform.machine(),
        "cpu_count_logical": os.cpu_count(),
        "btf_vmlinux": btf,
        "sched_ext_state": scx_state,
        "cpu_governor": governor,
        "scx_version": probe(["scx_rusty", "--version"]) or "not-installed",
        "profile": args.profile,
        "baseline": args.baseline,
        "reps": args.reps,
        "mode": args.mode,
        "methodology": "team-repo docs/methodology.md v0.1",
        "fixed_vars": {
            "cpuset": "0-15",
            "governor": "performance",
            "turbo": "off",
            "applied": False,
            "note": "skeleton does not modify the host; real runs must apply and verify these",
        },
    }
    write_json(args.out, data)
    sys.stdout.write("  fingerprint -> %s (kernel=%s, sched_ext=%s)\n"
                      % (args.out, kernel, scx_state))
    return 0


def cmd_merge(args):
    parts = sorted(glob.glob(os.path.join(args.dir, "parts", "rep-%s-*.json" % args.rep)))
    if not parts:
        sys.stderr.write("no parts for rep %s in %s\n" % (args.rep, args.dir))
        return 2
    docs = [read_json(p) for p in parts]
    merged = {
        "schema_version": "0.1",
        "rep": args.rep,
        "profile": docs[0].get("profile"),
        "baseline": docs[0].get("baseline"),
        "mode": docs[0].get("mode"),
        "measured": all(d.get("measured") is True for d in docs),
        "workloads": dict((d["workload"], d) for d in docs),
        "note": "merged from %d workload part files" % len(parts),
    }
    out = os.path.join(args.dir, "raw", "rep-%s.json" % args.rep)
    write_json(out, merged)
    sys.stdout.write("  rep %s -> %s (%d workloads)\n" % (args.rep, out, len(parts)))
    return 0


def cmd_summary(args):
    files = sorted(glob.glob(os.path.join(args.dir, "raw", "rep-*.json")))
    if not files:
        sys.stderr.write("no raw/rep-*.json in %s\n" % args.dir)
        return 2
    docs = [read_json(p) for p in files]
    measured = all(d.get("measured") is True for d in docs)

    buckets = {}
    for doc in docs:
        for wl_name, wl in doc.get("workloads", {}).items():
            for key, val in wl.get("metrics", {}).items():
                buckets.setdefault("%s.%s" % (wl_name, key), []).append(val)

    metrics = {}
    for key, values in sorted(buckets.items()):
        numeric = [v for v in values if isinstance(v, (int, float)) and not isinstance(v, bool)]
        if measured and numeric:
            metrics[key] = {
                "median": median(numeric),
                "iqr": iqr(numeric),
                "n": len(numeric),
                "values": numeric,
            }
        else:
            metrics[key] = {
                "median": None,
                "iqr": None,
                "n": 0,
                "values": [],
            }

    data = {
        "schema_version": "0.1",
        "status": "measured" if measured else "placeholder",
        "measured": measured,
        "profile": docs[0].get("profile"),
        "baseline": docs[0].get("baseline"),
        "reps_expected": args.reps,
        "reps_found": len(files),
        "metrics": metrics,
        "switch_count": None,
        "degradation_rate": None,
        "methodology": "team-repo docs/methodology.md v0.1 (60s steady, 10s warmup, N=5, median+IQR)",
        "note": "placeholder values are null; never cite them as results" if not measured
                else "produced from measured raw files",
    }
    out = os.path.join(args.dir, "summary.json")
    write_json(out, data)
    sys.stdout.write("  summary -> %s (status=%s, reps=%d)\n"
                     % (out, data["status"], len(files)))
    return 0


def main():
    ap = argparse.ArgumentParser(description="Eval summarizer (skeleton v0.1)")
    sub = ap.add_subparsers(dest="cmd")

    p1 = sub.add_parser("fingerprint")
    p1.add_argument("--out", required=True)
    p1.add_argument("--profile", default="l3")
    p1.add_argument("--baseline", default="a")
    p1.add_argument("--reps", type=int, default=5)
    p1.add_argument("--mode", default="skeleton")

    p2 = sub.add_parser("merge")
    p2.add_argument("--dir", required=True)
    p2.add_argument("--rep", required=True)

    p3 = sub.add_parser("summary")
    p3.add_argument("--dir", required=True)
    p3.add_argument("--reps", type=int, default=5)

    args = ap.parse_args()
    if args.cmd == "fingerprint":
        return cmd_fingerprint(args)
    if args.cmd == "merge":
        return cmd_merge(args)
    if args.cmd == "summary":
        return cmd_summary(args)
    ap.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
