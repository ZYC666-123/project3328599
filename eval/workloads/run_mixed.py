#!/usr/bin/env python3
"""混合型负载: sysbench CPU + redis-benchmark 并发。

流程:
  1. 确认 sysbench 与 redis-benchmark 可用，redis-server 在监听
  2. 预热 warmup 秒（sysbench 跑一遍丢弃）
  3. 正式: sysbench CPU 与 redis-benchmark 同时运行 duration 秒
  4. 汇总 redis 的 p99、吞吐（eps），以及整段期间的上下文切换增量
  5. stdout 最后一行输出 JSON 指标

依据: docs/methodology.md v0.1 第 4 节 "sysbench cpu + redis-benchmark 并发"。
"""

import argparse
import json
import re
import shutil
import socket
import subprocess
import sys
import time


def fail(msg, code=4):
    sys.stderr.write("%s\n" % msg)
    return code


def read_ctxt():
    with open("/proc/stat", "r", encoding="utf-8") as fh:
        for line in fh:
            if line.startswith("ctxt "):
                return int(line.split()[1])
    return 0


def check_redis(host="127.0.0.1", port=6379, timeout=3):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with socket.create_connection((host, port), timeout=1):
                return True
        except OSError:
            time.sleep(0.3)
    return False


def parse_redis_bench(stdout):
    """解析 redis-benchmark -q 输出。

    实际格式（7.x，一行一个测试项，进度行用 \\r 刷新）:
        GET: rps=0.0 (overall: -nan) avg_msec=-nan (overall: -nan)
        GET: 68181.82 requests per second, p50=0.095 msec
        SET: 65432.10 requests per second, p50=0.101 msec

    只采纳「最终汇总行」（含 requests per second 且 p50 有效）。
    """
    eps = None
    p50_ms = None

    for raw in stdout.replace("\r", "\n").splitlines():
        line = raw.strip()
        m = re.search(r"([\d.]+)\s+requests per second,\s*p50=([\d.]+)\s*msec", line)
        if m:
            # set 与 get 交替出现，取最后一次（GET 通常在后）
            eps = float(m.group(1))
            p50_ms = float(m.group(2))

    return p50_ms, eps


def main():
    ap = argparse.ArgumentParser(description="Mixed workload: sysbench CPU + redis-benchmark")
    ap.add_argument("--duration", type=int, default=60)
    ap.add_argument("--warmup", type=int, default=10)
    ap.add_argument("--cpuset", default="")
    ap.add_argument("--redis-host", default="127.0.0.1")
    ap.add_argument("--redis-port", type=int, default=6379)
    args = ap.parse_args()

    for c in ("sysbench", "redis-benchmark"):
        if not shutil.which(c):
            return fail("E_DEPENDENCY: missing %s; see eval/README-运行说明.md" % c)

    if not check_redis(args.redis_host, args.redis_port):
        return fail("E_REDIS: %s:%d not reachable; start redis-server first"
                    % (args.redis_host, args.redis_port))

    taskset = ["taskset", "-c", args.cpuset] if args.cpuset else []

    if args.warmup > 0:
        sys.stderr.write("warmup %ss (discarded) ...\n" % args.warmup)
        subprocess.run(taskset + ["sysbench", "cpu", "--time=%d" % args.warmup, "run"],
                       capture_output=True, text=True)

    sys.stderr.write("concurrent run %ss ...\n" % args.duration)
    ctxt0 = read_ctxt()
    start = time.monotonic()

    sb = subprocess.Popen(
        taskset + ["sysbench", "cpu", "--time=%d" % args.duration, "run"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    rb = subprocess.Popen(
        taskset + ["redis-benchmark", "-h", args.redis_host, "-p", str(args.redis_port),
                   "-n", "1000000", "-c", "50", "-t", "set,get", "-q"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )

    try:
        rb_out, rb_err = rb.communicate(timeout=args.duration + 120)
    except subprocess.TimeoutExpired:
        rb.kill()
        rb_out, rb_err = rb.communicate()
        sys.stderr.write("redis-benchmark timed out, killed\n")

    try:
        sb_out, sb_err = sb.communicate(timeout=60)
    except subprocess.TimeoutExpired:
        sb.kill()
        sb_out, sb_err = sb.communicate()

    elapsed = time.monotonic() - start
    ctxt1 = read_ctxt()

    if rb.returncode != 0:
        sys.stderr.write(rb_err[-1200:])
        return fail("E_REDIS_BENCH: rc=%d" % rb.returncode, 5)
    if sb.returncode != 0:
        sys.stderr.write(sb_err[-1200:])
        return fail("E_SYSBENCH: rc=%d" % sb.returncode, 5)

    p50_ms, eps = parse_redis_bench(rb_out)
    if p50_ms is None or eps is None:
        sys.stderr.write(rb_out[-2000:])
        return fail("E_PARSE: cannot parse redis-benchmark output", 6)

    metrics = {
        # redis-benchmark -q 只提供 p50，不提供 p99；
        # 字段名如实标为 p50，不用 p50 冒充 p99。
        "redis_p50_us": round(p50_ms * 1000.0, 2),
        "throughput_eps": round(eps, 2),
        "ctx_switch_count": int(ctxt1 - ctxt0),
        "elapsed_s": round(elapsed, 2),
    }
    print(json.dumps(metrics, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
