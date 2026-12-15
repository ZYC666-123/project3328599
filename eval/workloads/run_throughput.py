#!/usr/bin/env python3
"""吞吐型负载: 固定源码树 make -j<N> 并行编译。

流程:
  1. 确认 make 与 gcc 可用
  2. 确认源码树存在（--src 指定；默认用 /usr/src/ace-build-tree）
  3. 预热: 一次 clean + 编译（结果丢弃）
  4. 正式: clean 后计时编译到完成，记录耗时与 CPU 利用率
  5. stdout 最后一行输出 JSON 指标

关键约束（methodology v0.5 §4/§5，2026-12-15 修订）:
  - 源码树与编译器版本必须固定，否则不同轮次不可比。
  - jobs 取 **cpuset 的核数**（不写死 16，也不取全机核数）：绑 16 核就 -j16，
    否则 2 倍超订会让编译时长混入调度争抢开销。L2-bare 裸机与 L2-vm 虚机
    核数不同，jobs 随之不同，两者结果不可直接比较（指纹里记录 jobs 与核数）。
  - 本负载是批次任务，按时长本身度量，不做 60s 稳态，也不用补睡凑时长；
    --duration 不参与计算。
  - 预热只做一次：多轮采集时由调用方仅在首轮传 --warmup >0，其余轮次传 0，
    否则每轮都预热会让后几轮偏"热"，压低 IQR 造成假稳定。
  - cpu_util 的分母是 /proc/stat 的**全系统** jiffies。绑 16 核跑 32 逻辑 CPU 的机器，
    该指标理论上限约 50%，故另给 cpu_busy_cores（进程树 CPU 秒 / 墙钟秒）表示
    cpuset 内的实际并行度，报告须同时标注两者口径。
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import time

try:
    import resource
except ImportError:  # 非 Linux 上仅用于本机语法/流程校验；真实采集不在该平台进行
    resource = None


def fail(msg, code=4):
    sys.stderr.write("%s\n" % msg)
    return code


def cpu_total_jiffies():
    with open("/proc/stat", "r", encoding="utf-8") as fh:
        parts = fh.readline().split()
    vals = [int(x) for x in parts[1:9]]
    idle = vals[3] + (vals[4] if len(vals) > 4 else 0)
    return sum(vals), idle


def children_cpu_seconds():
    """进程树累计 CPU 秒（user+sys）。

    RUSAGE_CHILDREN 包含已回收的子进程及其已回收的后代，make 回收 gcc 后会把
    它们的 CPU 时间累加上来，因此前后差分即本次构建消耗的 CPU 秒数。
    """
    if resource is None:
        return 0.0
    ru = resource.getrusage(resource.RUSAGE_CHILDREN)
    return ru.ru_utime + ru.ru_stime


def cpuset_cores(spec):
    """把 '0-15' / '0-7,16-23' 解析成核数；空串表示全部核。"""
    total = os.cpu_count() or 1
    if not spec:
        return total
    count = 0
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            lo, _, hi = part.partition("-")
            try:
                count += int(hi) - int(lo) + 1
            except ValueError:
                return None
        else:
            try:
                int(part)
            except ValueError:
                return None
            count += 1
    return count or total


def resolve_jobs(override, cpuset=""):
    """并行度：优先 --jobs；否则取 **cpuset 的核数**，不是全机核数。

    绑 16 核却用全机 32 核去 -j32，是 2 倍超订：编译时长会混入调度争抢带来的
    额外开销，与"固定变量：绑 P 核"的口径自相矛盾，跨基线比较时这个开销还会
    随调度器变化——等于把被测对象混进了负载定义里。
    因此 jobs 一律不超过绑核数；cpuset 解析失败时才退回全机核数。
    """
    if override and override > 0:
        return override
    n = cpuset_cores(cpuset)
    if n and n > 0:
        return n
    try:
        import multiprocessing
        return max(1, multiprocessing.cpu_count())
    except Exception:
        return 1


def timed_build(src, jobs, cpuset):
    """执行 make clean && make -jN，返回 (seconds, cpu_util_percent, busy_cores, rc)。

    cpu_util_percent 是系统级口径（/proc/stat 全系统 jiffies），
    busy_cores 是进程树口径（CPU 秒 / 墙钟秒），用于证明 cpuset 内并行度。
    """
    clean_cmd = ["make", "clean"]
    build_cmd = ["make", "-j%d" % jobs]
    if cpuset:
        clean_cmd = ["taskset", "-c", cpuset] + clean_cmd
        build_cmd = ["taskset", "-c", cpuset] + build_cmd

    clean = subprocess.run(clean_cmd, cwd=src, capture_output=True, text=True)
    if clean.returncode != 0:
        # clean 失败（没有 clean 目标、或 *.o 清不掉）时不能继续往下测：
        # 上一轮的 .o 还在，make 会退化成增量编译甚至 "Nothing to be done"，
        # duration_s 会小到失真（可能 <0.1s），而且看起来还"很稳定"。
        sys.stderr.write("E_CLEAN: 'make clean' rc=%d in %s\n"
                         % (clean.returncode, src))
        sys.stderr.write((clean.stderr or clean.stdout or "")[-800:])
        return None, None, None, clean.returncode or 1

    c0 = children_cpu_seconds()
    t0_total, i0_idle = cpu_total_jiffies()
    start = time.monotonic()
    proc = subprocess.run(build_cmd, cwd=src, capture_output=True, text=True)
    elapsed = time.monotonic() - start
    t1_total, i1_idle = cpu_total_jiffies()
    c1 = children_cpu_seconds()

    if proc.returncode != 0:
        sys.stderr.write(proc.stdout[-1500:])
        sys.stderr.write(proc.stderr[-1500:])
        return None, None, None, proc.returncode

    d_total = t1_total - t0_total
    d_idle = i1_idle - i0_idle
    util = 0.0 if d_total <= 0 else (1.0 - d_idle / d_total) * 100.0
    busy = 0.0 if elapsed <= 0 else (c1 - c0) / elapsed
    return elapsed, util, busy, 0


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

    jobs = resolve_jobs(args.jobs, args.cpuset)
    sys.stderr.write("source tree: %s, jobs=%d, cpuset=%s\n"
                     % (args.src, jobs, args.cpuset or "all"))

    if args.warmup > 0:
        sys.stderr.write("warmup build (discarded) ...\n")
        _, _, _, rc = timed_build(args.src, jobs, args.cpuset)
        if rc:
            return fail("E_WARMUP: warmup build failed rc=%d" % rc, 5)
    else:
        sys.stderr.write("warmup build skipped (--warmup 0)\n")

    sys.stderr.write("measured build ...\n")
    elapsed, util, busy, rc = timed_build(args.src, jobs, args.cpuset)
    if rc:
        return fail("E_BUILD: build failed rc=%d" % rc, 5)

    metrics = {
        "duration_s": round(elapsed, 3),
        "cpu_util": round(util, 2),
        "cpu_util_scope": "system-wide",
        "cpu_busy_cores": round(busy, 2),
        "cpuset_cores": cpuset_cores(args.cpuset),
        "total_cores": os.cpu_count(),
        "jobs": jobs,
    }
    print(json.dumps(metrics, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
