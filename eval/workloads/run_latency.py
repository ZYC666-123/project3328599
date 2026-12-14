#!/usr/bin/env python3
"""延迟型负载: nginx + wrk2 定速压测。

流程:
  1. 确认 nginx 与 wrk2 可用（缺失即失败，不降级）
  2. 确认本机 nginx 已在监听（不在则报错，不擅自启停系统服务）
  3. 预热 warmup 秒并丢弃结果
  4. 正式压测 duration 秒，解析 wrk2 的延迟分位与超时数
  5. stdout 最后一行输出 JSON 指标，供 _emit.py 收集

依据: docs/methodology.md v0.1 第 4 节 "nginx + wrk2 -R <定速> -t8 -c64 -d60"。
"""

import argparse
import json
import re
import shutil
import subprocess
import sys
import time

# wrk2 定速: 2500 rps 是 8 核虚机能稳定给出的量级；L3 32 逻辑 CPU 可提高。
DEFAULT_RATE = 2500
DEFAULT_THREADS = 8
DEFAULT_CONNS = 64


def fail(msg, code=4):
    sys.stderr.write("%s\n" % msg)
    return code


def check_deps():
    missing = [c for c in ("nginx", "wrk2") if not shutil.which(c)]
    if missing:
        return fail("E_DEPENDENCY: missing %s; see eval/README-运行说明.md" % ", ".join(missing))
    return 0


def check_nginx_listening(host, port, timeout=3):
    import socket
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with socket.create_connection((host, port), timeout=1):
                return True
        except OSError:
            time.sleep(0.3)
    return False


def parse_wrk2(stdout):
    """解析 wrk2 输出。

    加 --latency 后 wrk2 打印四列表格（单位 ms，表头两行）:
        Latency  Percentile  TotalCount  1/(1-Percentile)
        1.234    0.500000           1234        2.00
        ...
        4.567    0.990000           2456       100.00
        9.876    0.999000           2478      1000.00

    末尾汇总:
        Non-2xx or 3xx responses: 12
        2494 requests in 5.02s, 8.92MB read
    """
    p50 = p99 = p999 = None
    reqs = None
    non2xx = 0
    # wrk2 的采样点不保证正好落在 0.5/0.99/0.999，可能给 0.989844 这类值。
    # 因此收集全部 (分位, 延迟)，取「第一个 >= 目标分位」的行，等价于上界估计。
    rows = []

    for line in stdout.splitlines():
        s = line.strip()

        # 四列表格行: <latency_ms> <percentile_0to1> <count> <1/(1-p)>
        m = re.match(r"^([\d.]+)\s+(0\.\d+|1\.000000)\s+(\d+)\s+([\d.]+|inf)$", s)
        if m:
            rows.append((float(m.group(2)), float(m.group(1)) * 1000.0))  # ms -> us
            continue

        m = re.search(r"Non-2xx or 3xx responses:\s*(\d+)", s)
        if m:
            non2xx = int(m.group(1))
            continue

        m = re.match(r"^(\d+)\s+requests in", s)
        if m:
            reqs = int(m.group(1))

    def at(target):
        for pct, us in rows:          # wrk2 表按分位升序，天然有序
            if pct >= target:
                return us
        return None

    p50 = at(0.5)
    p99 = at(0.99)
    p999 = at(0.999)

    return {"p50_us": p50, "p99_us": p99, "p999_us": p999,
            "requests": reqs, "non2xx": non2xx}


def run_wrk2(url, rate, threads, conns, duration, cpuset):
    # --latency 必须加，否则 wrk2 只打印平均值汇总，没有分位数表。
    cmd = ["wrk2", "-t", str(threads), "-c", str(conns),
           "-R", str(rate), "-d", "%ds" % duration, "--latency", url]
    if cpuset:
        cmd = ["taskset", "-c", cpuset] + cmd
    proc = subprocess.run(cmd, capture_output=True, text=True)
    return proc.returncode, proc.stdout, proc.stderr


def main():
    ap = argparse.ArgumentParser(description="Latency workload: nginx + wrk2")
    ap.add_argument("--duration", type=int, default=60)
    ap.add_argument("--warmup", type=int, default=10)
    ap.add_argument("--cpuset", default="")
    ap.add_argument("--url", default="http://127.0.0.1:80/")
    ap.add_argument("--rate", type=int, default=DEFAULT_RATE)
    ap.add_argument("--threads", type=int, default=DEFAULT_THREADS)
    ap.add_argument("--conns", type=int, default=DEFAULT_CONNS)
    args = ap.parse_args()

    rc = check_deps()
    if rc:
        return rc

    host, port = "127.0.0.1", 80
    if not check_nginx_listening(host, port):
        return fail("E_NGINX: %s:%d not reachable; start nginx before running "
                    "(systemctl start nginx)" % (host, port))

    sys.stderr.write("warmup %ss (discarded) ...\n" % args.warmup)
    wrk_rc, _, wrk_err = run_wrk2(args.url, args.rate, args.threads,
                                  args.conns, args.warmup, args.cpuset)
    if wrk_rc != 0:
        sys.stderr.write(wrk_err[-1500:])
        return fail("E_WARMUP: wrk2 warmup failed rc=%d" % wrk_rc, 5)

    sys.stderr.write("measure %ss at %d rps ...\n" % (args.duration, args.rate))
    rc2, out, err = run_wrk2(args.url, args.rate, args.threads,
                             args.conns, args.duration, args.cpuset)
    if rc2 != 0:
        sys.stderr.write(err[-1500:])
        return fail("E_WRK2: measurement failed rc=%d" % rc2, 5)

    parsed = parse_wrk2(out)
    if parsed["p50_us"] is None:
        sys.stderr.write(out[-2000:])
        return fail("E_PARSE: cannot find latency percentiles in wrk2 output", 6)

    total = (parsed["requests"] or 0) + parsed["non2xx"]
    timeout_rate = (parsed["non2xx"] / total) if total else 0.0

    metrics = {
        "p50_us": round(parsed["p50_us"], 2),
        "p99_us": round(parsed["p99_us"], 2) if parsed["p99_us"] is not None else None,
        "p999_us": round(parsed["p999_us"], 2) if parsed["p999_us"] is not None else None,
        "timeout_rate": round(timeout_rate, 6),
        "requests": parsed["requests"],
    }
    print(json.dumps(metrics, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
