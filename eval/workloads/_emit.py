#!/usr/bin/env python3
"""Workload 输出发射器（骨架 v0.1）。

骨架模式只生成带 measured=false 的占位 JSON，用于验证流程与数据格式。
真实模式未接入负载时直接报错退出，不生成任何伪造数据。
"""

import argparse
import json
import os
import sys

COMMANDS = {
    "latency": "nginx + wrk2 -R <rate> -t8 -c64 -d60 http://127.0.0.1/",
    "throughput": "make -j16 (fixed source tree + compiler version)",
    "mixed": "sysbench cpu + redis-benchmark (concurrent)",
}

METRICS = {
    "latency": ["p50_us", "p99_us", "p999_us", "timeout_rate"],
    "throughput": ["duration_s", "cpu_util"],
    "mixed": ["p99_us", "throughput_eps", "ctx_switch_count"],
}


def main():
    ap = argparse.ArgumentParser(description="Emit one workload result JSON")
    ap.add_argument("--out", required=True)
    ap.add_argument("--workload", required=True, choices=sorted(COMMANDS))
    ap.add_argument("--rep", type=int, required=True)
    ap.add_argument("--profile", default="l3")
    ap.add_argument("--baseline", default="a")
    ap.add_argument("--mode", default="skeleton", choices=["skeleton", "real"])
    ap.add_argument("--duration", type=int, default=60)
    ap.add_argument("--warmup", type=int, default=10)
    args = ap.parse_args()

    if args.mode == "real":
        sys.stderr.write(
            "[%s] real execution is not wired in skeleton v0.1; "
            "run the command below on the L3 host and place its raw output manually.\n"
            "  %s\n" % (args.workload, COMMANDS[args.workload])
        )
        return 3

    payload = {
        "schema_version": "0.1",
        "workload": args.workload,
        "rep": args.rep,
        "profile": args.profile,
        "baseline": args.baseline,
        "mode": args.mode,
        "measured": False,
        "duration_s": args.duration,
        "warmup_s": args.warmup,
        "metrics": dict((k, None) for k in METRICS[args.workload]),
        "command": COMMANDS[args.workload],
        "note": "skeleton placeholder; not a measurement; must not appear in the report",
    }
    out_dir = os.path.dirname(os.path.abspath(args.out))
    if out_dir and not os.path.isdir(out_dir):
        os.makedirs(out_dir)
    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2, sort_keys=True)
        fh.write("\n")
    sys.stdout.write("  %-10s rep %s -> %s\n" % (args.workload, args.rep, args.out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
