#!/usr/bin/env python3
"""Workload 结果发射器: 负责写单轮单负载 JSON。

两种模式:
  skeleton  不执行任何负载，输出 measured=false 的占位结构，仅供流程与格式验证。
  real      执行真实负载并记录实测值；依赖缺失或负载失败时以非 0 退出，绝不写伪数据。

依据: 团队仓 eval/README.md 数据格式 与 docs/methodology.md v0.1 第 4、8 节。
"""

import argparse
import json
import os
import subprocess
import sys
import time

# 各负载的指标字段，必须与 summarize.py 的聚合口径一致。
METRIC_FIELDS = {
    "latency": ["p50_us", "p99_us", "p999_us", "timeout_rate", "requests"],
    "throughput": ["duration_s", "cpu_util", "jobs"],
    "mixed": ["redis_p50_us", "throughput_eps", "ctx_switch_count"],
}


def now_iso():
    return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime())


def write_result(out_path, payload):
    out_dir = os.path.dirname(os.path.abspath(out_path))
    if out_dir and not os.path.isdir(out_dir):
        os.makedirs(out_dir)
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2, sort_keys=True)
        fh.write("\n")


def skeleton_payload(args, command_hint):
    return {
        "schema_version": "0.2",
        "workload": args.workload,
        "rep": args.rep,
        "profile": args.profile,
        "baseline": args.baseline,
        "mode": "skeleton",
        "measured": False,
        "started_at": now_iso(),
        "duration_s": args.duration,
        "warmup_s": args.warmup,
        "cpuset": args.cpuset,
        "metrics": dict((k, None) for k in METRIC_FIELDS[args.workload]),
        "command": command_hint,
        "note": "skeleton placeholder; not a measurement; must not appear in the report",
    }


def real_payload(args, command_hint, metrics, extra=None):
    payload = {
        "schema_version": "0.2",
        "workload": args.workload,
        "rep": args.rep,
        "profile": args.profile,
        "baseline": args.baseline,
        "mode": "real",
        "measured": True,
        "started_at": now_iso(),
        "duration_s": args.duration,
        "warmup_s": args.warmup,
        "cpuset": args.cpuset,
        "metrics": metrics,
        "command": command_hint,
    }
    if extra:
        payload.update(extra)
    return payload


def run(cmd, quiet=False):
    """执行命令，返回 (returncode, stdout, stderr)。"""
    proc = subprocess.run(
        cmd, shell=isinstance(cmd, str), capture_output=True, text=True
    )
    if not quiet and proc.returncode != 0:
        sys.stderr.write(proc.stdout[-2000:])
        sys.stderr.write(proc.stderr[-2000:])
    return proc.returncode, proc.stdout, proc.stderr


def die(code, msg):
    sys.stderr.write("E_%s: %s\n" % (msg, ""))
    return code


def main():
    ap = argparse.ArgumentParser(description="Emit one workload result JSON")
    ap.add_argument("--out", required=True)
    ap.add_argument("--workload", required=True, choices=sorted(METRIC_FIELDS))
    ap.add_argument("--rep", type=int, required=True)
    ap.add_argument("--profile", default="l3")
    ap.add_argument("--baseline", default="a")
    ap.add_argument("--mode", default="skeleton", choices=["skeleton", "real"])
    ap.add_argument("--duration", type=int, default=60)
    ap.add_argument("--warmup", type=int, default=10)
    ap.add_argument("--cpuset", default="")
    args = ap.parse_args()

    # 各负载的真实实现委托给同目录的 run_<workload>.py，便于单测与复用。
    runner = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                          "run_%s.py" % args.workload)

    if args.mode == "skeleton":
        payload = skeleton_payload(args, "see run_%s.py" % args.workload)
        write_result(args.out, payload)
        sys.stdout.write("  %-10s rep %s -> %s (skeleton)\n"
                         % (args.workload, args.rep, args.out))
        return 0

    if not os.path.exists(runner):
        sys.stderr.write("E_RUNNER: %s not found\n" % runner)
        return 3

    cmd = [sys.executable, runner,
           "--duration", str(args.duration),
           "--warmup", str(args.warmup),
           "--cpuset", args.cpuset]
    rc, out, err = run(cmd)
    if rc != 0:
        sys.stderr.write("workload %s failed (rc=%d)\n" % (args.workload, rc))
        return rc

    try:
        metrics = json.loads(out.strip().splitlines()[-1])
    except Exception as exc:
        sys.stderr.write("E_PARSE: cannot parse runner output: %s\n" % exc)
        sys.stderr.write(out[-1000:])
        return 5

    payload = real_payload(args, " ".join(cmd), metrics)
    write_result(args.out, payload)
    sys.stdout.write("  %-10s rep %s -> %s (measured)\n"
                     % (args.workload, args.rep, args.out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
