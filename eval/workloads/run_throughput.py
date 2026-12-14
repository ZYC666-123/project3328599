#!/usr/bin/env python3
"""吞吐型负载: 固定源码树 make -j<N> 并行编译。

流程:
  1. 确认 make 与 gcc 可用
  2. 确认源码树存在（--src 指定；默认用 /usr/src/ace-build-tree）
  3. 预热: 一次 clean + 编译（结果丢弃）
  4. 正式: clean 后计时编译到完成，记录耗时与平均 CPU 利用率
  5. stdout 最后一行输出 JSON 指标

关键约束（methodology v0.1 §4/§5）:
  - 源码树与编译器版本必须固定，否则不同轮次不可比。
  - jobs 由 CPU 数决定，不写死 16；L3 数据机 32 逻辑 CPU 与 L2 虚机 8 核结果不可直接比较。
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import time


def fail(msg, code=4):
    sys.stderr.write("%s\n" % msg)
    return code


def cpu_total_jiffies():
    with open("/proc/stat", "r", encoding="utf-8") as fh:
        parts = fh.readline().split()
    vals = [int(x) for x in parts[1:9]]
    idle = vals[3] + (vals[4] if len(vals) > 4 else 0)
    return sum(vals), idle


def resolve_jobs(override):
    if override and override > 0:
        return override
    try:
        import multiprocessing
        return max(1, multiprocessing.cpu_count())
    except Exception:
        return 1


def timed_build(src, jobs, cpuset):
    """执行 make clean && make -jN，返回 (seconds, cpu_util_percent)。"""
    clean_cmd = ["make", "clean"]
    build_cmd = ["make", "-j%d" % jobs]
    if cpuset:
        clean_cmd = ["taskset", "-c", cpuset] + clean_cmd
        build_cmd = ["taskset", "-c", cpuset] + build_cmd

    subprocess.run(clean_cmd, cwd=src, capture_output=True, text=True)

    t0_total, i0_idle = cpu_total_jiffies()
    start = time.monotonic()
    proc = subprocess.run(build_cmd, cwd=src, capture_output=True, text=True)
    elapsed = time.monotonic() - start
    t1_total, i1_idle = cpu_total_jiffies()

    if proc.returncode != 0:
        sys.stderr.write(proc.stdout[-1500:])
        sys.stderr.write(proc.stderr[-1500:])
        return None, None, proc.returncode

    d_total = t1_total - t0_total
    d_idle = i1_idle - i0_idle
    util = 0.0 if d_total <= 0 else (1.0 - d_idle / d_total) * 100.0
    return elapsed, util, 0


def main():
    ap = argparse.ArgumentParser(description="Throughput workload: parallel make")
    ap.add_argument("--duration", type=int, default=60, help="unused; build runs to completion")
    ap.add_argument("--warmup", type=int, default=10, help="0 disables warmup build")
    ap.add_argument("--cpuset", default="")
    ap.add_argument("--src", default=os.environ.get("ACE_BUILD_TREE", "/usr/src/ace-build-tree"))
    ap.add_argument("--jobs", type=int, default=0)
    args = ap.parse_args()

    for c in ("make", "gcc"):
        if not shutil.which(c):
            return fail("E_DEPENDENCY: missing %s; see eval/README-运行说明.md" % c)

    if not os.path.isdir(args.src):
        return fail("E_SRCTREE: %s not found. Set ACE_BUILD_TREE to a fixed source tree "
                    "(see eval/README-运行说明.md)." % args.src)

    if not os.path.exists(os.path.join(args.src, "Makefile")):
        return fail("E_SRCTREE: no Makefile in %s" % args.src)

    jobs = resolve_jobs(args.jobs)
    sys.stderr.write("source tree: %s, jobs=%d, cpuset=%s\n"
                     % (args.src, jobs, args.cpuset or "all"))

    if args.warmup > 0:
        sys.stderr.write("warmup build (discarded) ...\n")
        _, _, rc = timed_build(args.src, jobs, args.cpuset)
        if rc:
            return fail("E_WARMUP: warmup build failed rc=%d" % rc, 5)

    sys.stderr.write("measured build ...\n")
    elapsed, util, rc = timed_build(args.src, jobs, args.cpuset)
    if rc:
        return fail("E_BUILD: build failed rc=%d" % rc, 5)

    metrics = {
        "duration_s": round(elapsed, 3),
        "cpu_util": round(util, 2),
        "jobs": jobs,
    }
    print(json.dumps(metrics, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
