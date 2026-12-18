#!/usr/bin/env python3
"""延迟型负载: nginx + wrk2 定速压测。

流程:
  1. 确认 nginx 与 wrk2 可用（缺失即失败，不降级）
  2. 确认本机 nginx 已在监听（不在则报错，不擅自启停系统服务）
  3. 预热 warmup 秒并丢弃结果
  4. 正式压测 duration 秒，解析 wrk2 的延迟分位、HTTP error_rate 与 socket timeout 数
  5. stdout 最后一行输出 JSON 指标，供 _emit.py 收集

依据: docs/methodology.md v0.2 第 4 节 "nginx + wrk2 -R <定速> -t8 -c64 -d60"。
"""

import argparse
import json
import re
import shutil
import subprocess
import sys
import time

# wrk2 定速: 2500 rps 是 8 核虚机能稳定给出的量级；L2-bare 32 逻辑 CPU 可提高。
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
    """解析 wrk2 的 Detailed Percentile spectrum。

    加 --latency 后 wrk2 打印四列表格（延迟单位 ms）:
        Latency  Percentile  TotalCount  1/(1-Percentile)
        <ms>     <0..1>      <累计样本数>  <1/(1-p)>

    **分位点不是等距的**：HdrHistogram 每推进一段就把步长减半，所以 0.99 / 0.999
    这类"整数分位"通常并不落在输出点上，相邻两点是谁取决于 wrk2 版本与
    ticksPerHalfDistance。任何"98.4% 和 99.2%"式的写死说法都不成立。

    Percentile 的含义是"≤该延迟的样本占比"，TotalCount 是该分位对应的累计样本数。
    若直接取"第一个 >= 目标分位的那一行"，得到的是一个**上界估计**：偏高的幅度
    取决于延迟曲线在那一段有多陡，而基线 A 与各策略的尾部斜率不同，这个偏差
    事后无法从数据里拆出来。所以这里按 TotalCount 在相邻两点之间线性插值，
    得到目标分位处的点估计；目标恰好落在采样点上时直接返回该点，结果与旧实现一致。
    """
    p50 = p99 = p999 = None
    reqs = None
    non2xx = 0
    socket_timeout_count = 0
    rows = []          # [(percentile, latency_us, total_count)]，按分位升序

    for line in stdout.splitlines():
        s = line.strip()

        # 四列表格行: <latency_ms> <percentile_0to1> <count> <1/(1-p)>
        m = re.match(r"^([\d.]+)\s+(0\.\d+|1\.000000)\s+(\d+)\s+([\d.]+|inf)$", s)
        if m:
            rows.append((float(m.group(2)), float(m.group(1)) * 1000.0,
                         int(m.group(3))))                       # ms -> us
            continue

        m = re.search(r"Non-2xx or 3xx responses:\s*(\d+)", s)
        if m:
            non2xx = int(m.group(1))
            continue

        # wrk2 示例: Socket errors: connect 0, read 0, write 0, timeout 0
        # 没有这行（无 socket 错误时可能省略）按 0 处理。
        m = re.search(r"Socket errors:\s*(.*)$", s)
        if m:
            timeout_match = re.search(r"\btimeout\s+(\d+)", m.group(1))
            if timeout_match:
                socket_timeout_count = int(timeout_match.group(1))
            continue

        m = re.match(r"^(\d+)\s+requests in", s)
        if m:
            reqs = int(m.group(1))

    def at(target):
        """目标分位处的延迟（us）。无采样点时返回 None。

        插值在**分位轴**上做：同一批样本里 p = c / N，所以"对 p 线性插值"与
        "按 TotalCount 对 c 线性插值"等价，但不依赖"最后一行 TotalCount 恰好等于
        请求总数"——存在 socket 超时时这两个数并不相等，用 TotalCount 定标会引入偏差。
        """
        if not rows:
            return None

        # 目标正好是某个采样点 -> 直接取该点。这一步保证"命中时与原实现完全相同"，
        # 改动只影响原先取上界的那些未命中情形。
        for pct, us, _cnt in rows:
            if abs(pct - target) < 1e-9:
                return us

        if target <= rows[0][0]:
            return rows[0][1]
        for i in range(1, len(rows)):
            p0, l0 = rows[i - 1][0], rows[i - 1][1]
            p1, l1 = rows[i][0], rows[i][1]
            if target > p1:
                continue
            if p1 == p0:
                # 分位严格递增，这里只是防御：真出现重复点时取上端，不当除数。
                return l1
            frac = (target - p0) / (p1 - p0)
            return l0 + (l1 - l0) * frac
        return rows[-1][1]

    p50 = at(0.5)
    p99 = at(0.99)
    p999 = at(0.999)

    return {"p50_us": p50, "p99_us": p99, "p999_us": p999,
            "requests": reqs, "non2xx": non2xx,
            "socket_timeout_count": socket_timeout_count}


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

    # p99 / p999 是 latency 的核心指标，缺失意味着样本不足或输出被截断。
    # 不能带着 null 继续写 measured=true：验收第 6 条只看 measured/status，
    # 会把这批"全过却缺数"的数据放行，等到画图时才发现没有尾部指标。
    for _key in ("p99_us", "p999_us"):
        if parsed[_key] is None:
            sys.stderr.write(out[-2000:])
            return fail("E_PARSE: %s 缺失（requests=%s），样本不足或 wrk2 输出被截断"
                        % (_key, parsed["requests"]), 6)

    # wrk2 的 "N requests in Xs" 是总请求数，已经包含非 2xx 的响应；
    # 分母再加 non2xx 会重复计数，把错误率系统性低估。
    # error_rate 口径固定为 HTTP 非 2xx 响应占比 = non2xx / requests。
    # socket 超时单独记录绝对次数，来自 wrk2:
    #   Socket errors: connect N, read N, write N, timeout N
    # 不能把 error_rate 当超时率，也不能把 timeout 数算进 error_rate 分母。
    total = parsed["requests"] or 0
    error_rate = (parsed["non2xx"] / total) if total else 0.0

    metrics = {
        "p50_us": round(parsed["p50_us"], 2),
        "p99_us": round(parsed["p99_us"], 2) if parsed["p99_us"] is not None else None,
        "p999_us": round(parsed["p999_us"], 2) if parsed["p999_us"] is not None else None,
        "error_rate": round(error_rate, 6),
        "socket_timeout_count": parsed["socket_timeout_count"],
        "requests": parsed["requests"],
    }
    print(json.dumps(metrics, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
