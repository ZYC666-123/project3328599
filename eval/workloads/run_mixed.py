#!/usr/bin/env python3
"""混合型负载: sysbench CPU + redis-benchmark 并发。

流程:
  1. 确认 sysbench 与 redis-benchmark 可用，redis-server 在监听
  2. 预热 warmup 秒（sysbench 单独跑一遍丢弃；**redis 无预热**）
  3. 正式: 两者同时启动。sysbench 跑满 duration 秒；redis-benchmark 由 -n 决定何时结束
  4. 汇总 redis **GET** 的 p50 与 eps，以及从 start 到 sysbench 结束的上下文切换增量
  5. stdout 最后一行输出 JSON 指标

窗口（三个，互不相等，报告里必须分开写）:
  T_sb  = duration              sysbench --time 决定，约 60 s
  T_r   = 2e6 / redis_rps        -n 1000000 且 -t set,get，每个测试项各 1M 次，合计 2M
  重叠段 = min(T_sb, T_r)        只有这一段两个负载同时在跑

`ctx_switch_count` 覆盖整个 T_sb，其中 T_sb - T_r 段是 sysbench 单负载；
redis 退出那一刻没有 ctxt 采样点（只有 start 与 sysbench 结束两处），
所以"重叠段的 ctxt 增量"拿不到，事后也无法从单个总数里拆出来。

T_r 是 redis 吞吐的函数，也就是被测调度器的函数：调度器更差 -> rps 更低 -> T_r 更长
-> ctx 里双负载段占比变大。因此 A/B 的 ctx_switch_count 之差混入了构成比例差异，
该字段只能作趋势参考，不能当"混合负载干扰代价"的精确度量。
是否改为固定窗口（redis 循环跑满 duration）属口径变更，仍需团队确认，当前实现保持
redis 由 -n 决定时长；该字段只作趋势参考，不作精确度量。

依据: docs/methodology.md §4 "sysbench cpu + redis-benchmark 并发"。
"""

import argparse
import json
import re
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path


def fail(msg, code=4):
    sys.stderr.write("%s\n" % msg)
    return code


SYS_CPU = Path("/sys/devices/system/cpu")
PROC = Path("/proc")


def parse_cpu_list(value):
    """解析 taskset / Cpus_allowed_list 的 CPU 列表，如 "0-7,10-11"。"""
    if not isinstance(value, str) or not value.strip():
        raise ValueError("empty CPU list")
    cpus = set()
    for raw in value.strip().split(","):
        part = raw.strip()
        if not part:
            raise ValueError("empty item in CPU list %r" % value)
        if "-" in part:
            lo_s, sep, hi_s = part.partition("-")
            if not lo_s.isdigit() or not hi_s.isdigit() or "-" in hi_s:
                raise ValueError("invalid CPU range %r" % part)
            lo, hi = int(lo_s), int(hi_s)
            if lo > hi:
                raise ValueError("invalid CPU range %r" % part)
            cpus.update(range(lo, hi + 1))
        else:
            if not part.isdigit():
                raise ValueError("invalid CPU %r" % part)
            cpus.add(int(part))
    if not cpus:
        raise ValueError("empty CPU list")
    return sorted(cpus)


def format_cpu_list(cpus):
    cpus = sorted(set(int(c) for c in cpus))
    if not cpus:
        raise ValueError("empty CPU list")
    spans, start, prev = [], cpus[0], cpus[0]
    for cpu in cpus[1:]:
        if cpu == prev + 1:
            prev = cpu
            continue
        spans.append(str(start) if start == prev else "%d-%d" % (start, prev))
        start = prev = cpu
    spans.append(str(start) if start == prev else "%d-%d" % (start, prev))
    return ",".join(spans)


def validate_split(cpuset, server_cpus, client_cpus, sysfs_cpu_root=SYS_CPU):
    """校验 mixed 分核布局：两组非空、不相交、落在 --cpuset 内且不共享 SMT 兄弟。"""
    base = set(parse_cpu_list(cpuset))
    server = set(parse_cpu_list(server_cpus))
    client = set(parse_cpu_list(client_cpus))
    if not server or not client:
        raise ValueError("--server-cpus and --client-cpus must both be nonempty")
    if server & client:
        raise ValueError("server/client CPU sets overlap: %s"
                         % format_cpu_list(server & client))
    if not server <= base:
        raise ValueError("server CPUs %s not within --cpuset %s"
                         % (format_cpu_list(server - base), format_cpu_list(base)))
    if not client <= base:
        raise ValueError("client CPUs %s not within --cpuset %s"
                         % (format_cpu_list(client - base), format_cpu_list(base)))
    root = Path(sysfs_cpu_root)
    for cpu in sorted(server | client):
        siblings_path = root / ("cpu%d" % cpu) / "topology" / "thread_siblings_list"
        try:
            siblings = set(parse_cpu_list(siblings_path.read_text().strip()))
        except (OSError, ValueError) as exc:
            raise ValueError("cannot read SMT topology for CPU %d: %s" % (cpu, exc))
        if cpu not in siblings:
            raise ValueError("SMT topology for CPU %d does not list itself: %s"
                             % (cpu, siblings_path))
        overlap = (siblings & (client if cpu in server else server))
        if overlap:
            raise ValueError("server/client sets share physical core: CPU %d siblings %s"
                             % (cpu, siblings_path))
    return {
        "sysbench_cpus": format_cpu_list(base),
        "redis_server_cpus": format_cpu_list(server),
        "redis_client_cpus": format_cpu_list(client),
    }


def redis_info_server(host="127.0.0.1", port=6379, timeout=3):
    """直接发 RESP INFO server，避免依赖 redis-cli。"""
    request = b"*2\r\n$4\r\nINFO\r\n$6\r\nserver\r\n"
    with socket.create_connection((host, port), timeout=timeout) as sock:
        sock.sendall(request)
        buf = b""
        while b"\r\n" not in buf:
            chunk = sock.recv(4096)
            if not chunk:
                raise RuntimeError("empty response to Redis INFO server")
            buf += chunk
        header, _, rest = buf.partition(b"\r\n")
        if header.startswith(b"-"):
            raise RuntimeError("Redis INFO server error: %s"
                               % header[1:].decode("utf-8", "replace"))
        if header.startswith(b"$"):
            length = int(header[1:])
            if length < 0:
                return ""
            while len(rest) < length + 2:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                rest += chunk
            return rest[:length].decode("utf-8", "replace")
        if header.startswith(b"+"):
            return header[1:].decode("utf-8", "replace")
        raise RuntimeError("unexpected Redis response header: %r" % header)


def parse_redis_server_pid(info_text):
    match = re.search(r"^process_id:(\d+)\s*$", info_text, re.MULTILINE)
    if not match:
        raise ValueError("Redis INFO server has no process_id")
    return int(match.group(1))


def thread_allowed_lists(pid, proc_root=PROC):
    """读取进程所有线程的 Cpus_allowed_list；检查不到任何线程即失败。"""
    root = Path(proc_root) / str(pid)
    if not root.is_dir():
        raise ValueError("process %s not found under %s" % (pid, proc_root))
    task_root = root / "task"
    tasks = sorted(task_root.glob("[0-9]*")) if task_root.is_dir() else [root]
    allowed = {}
    for task in tasks:
        status = (task / "status") if task != root else (root / "status")
        try:
            text = status.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            raise ValueError("cannot read %s: %s" % (status, exc))
        value = None
        for line in text.splitlines():
            if line.startswith("Cpus_allowed_list:"):
                value = line.split(":", 1)[1].strip()
                break
        if not value:
            raise ValueError("%s has no Cpus_allowed_list" % status)
        allowed[task.name] = value
    if not allowed:
        raise ValueError("no threads found for PID %s" % pid)
    return allowed


def redis_server_affinity(host, port, expected_cpus, proc_root=PROC):
    info = redis_info_server(host, port)
    pid = parse_redis_server_pid(info)
    expected = set(parse_cpu_list(expected_cpus))
    actual = thread_allowed_lists(pid, proc_root=proc_root)
    bad = {tid: value for tid, value in actual.items()
           if set(parse_cpu_list(value)) != expected}
    if bad:
        detail = ", ".join("tid=%s allowed=%s" % (tid, value)
                           for tid, value in sorted(bad.items()))
        raise ValueError("redis-server pid=%d affinity mismatch: %s; expected %s"
                         % (pid, detail, expected_cpus))
    return pid, actual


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
    """解析 redis-benchmark -q 输出，按测试项名分别取值。

    真实格式（官方文档 7.x，-q 每个测试项打印一行，SET 先于 GET）:
        SET: 180180.17 requests per second, p50=0.143 msec
        GET: 175438.60 requests per second, p50=0.152 msec

    返回 {"set": (p50_ms, eps) | None, "get": (p50_ms, eps) | None}。

    **不按行序猜**。原实现是"取最后一条匹配行"，依赖 GET 恰好排在后面；
    一旦 GET 行缺失、或某版本把 p50 打成 -nan 使正则不匹配，就会静默把 SET 的
    数值当成 GET 记录，而字段名不变 —— 属于事后无法发现的错标。
    现在按前缀区分，调用方要求 GET 必须存在，缺失即 E_PARSE。
    """
    out = {"set": None, "get": None}
    for raw in stdout.replace("\r", "\n").splitlines():
        line = raw.strip()
        m = re.match(r"^(SET|GET):\s*([\d.]+)\s+requests per second,\s*p50=([\d.]+)\s*msec\s*$", line)
        if m:
            # group(1)=测试项名, group(2)=eps, group(3)=p50(ms)
            out[m.group(1).lower()] = (float(m.group(3)), float(m.group(2)))
    return out


def main():
    ap = argparse.ArgumentParser(description="Mixed workload: sysbench CPU + redis-benchmark")
    ap.add_argument("--duration", type=int, default=60)
    ap.add_argument("--warmup", type=int, default=10)
    ap.add_argument("--cpuset", default="")
    ap.add_argument("--server-cpus", default="",
                    help="mixed 分核布局: Redis 服务端允许的 CPU 列表")
    ap.add_argument("--client-cpus", default="",
                    help="mixed 分核布局: redis-benchmark 允许的 CPU 列表")
    ap.add_argument("--check-placement", action="store_true",
                    help="只校验分核布局（可选同时校验 Redis 服务端亲和），不跑负载")
    ap.add_argument("--verify-redis", action="store_true",
                    help="与 --check-placement 联用：验证 redis-server 实际亲和")
    ap.add_argument("--redis-host", default="127.0.0.1")
    ap.add_argument("--redis-port", type=int, default=6379)
    args = ap.parse_args()

    placement = None
    if args.server_cpus or args.client_cpus:
        if not args.server_cpus or not args.client_cpus:
            return fail("E_PLACEMENT: --server-cpus and --client-cpus must be provided together", 2)
        try:
            placement = validate_split(args.cpuset, args.server_cpus, args.client_cpus)
        except ValueError as exc:
            return fail("E_PLACEMENT: %s" % exc, 2)

    if args.check_placement:
        if placement is None:
            return fail("E_PLACEMENT: --check-placement requires --server-cpus and --client-cpus", 2)
        if args.verify_redis:
            try:
                pid, actual = redis_server_affinity(
                    args.redis_host, args.redis_port, placement["redis_server_cpus"])
            except Exception as exc:
                return fail("E_REDIS_AFFINITY: %s" % exc, 4)
            sys.stderr.write("redis-server pid=%d affinity verified: %s\n"
                             % (pid, ", ".join(sorted(set(actual.values())))))
        print(json.dumps(placement, ensure_ascii=False, sort_keys=True))
        return 0

    for c in ("sysbench", "redis-benchmark"):
        if not shutil.which(c):
            return fail("E_DEPENDENCY: missing %s; see eval/README-运行说明.md" % c)
    if (args.cpuset or placement) and not shutil.which("taskset"):
        return fail("E_DEPENDENCY: missing taskset")

    if not check_redis(args.redis_host, args.redis_port):
        return fail("E_REDIS: %s:%d not reachable; start redis-server first"
                    % (args.redis_host, args.redis_port))

    if placement is not None:
        try:
            pid, actual = redis_server_affinity(
                args.redis_host, args.redis_port, placement["redis_server_cpus"])
        except Exception as exc:
            return fail("E_REDIS_AFFINITY: %s" % exc, 4)
        sys.stderr.write("mixed split layout: redis-server pid=%d allowed=%s; "
                         "redis-benchmark=%s; sysbench/warmup=%s\n"
                         % (pid, ", ".join(sorted(set(actual.values()))),
                            placement["redis_client_cpus"], placement["sysbench_cpus"]))

    taskset = ["taskset", "-c", args.cpuset] if args.cpuset else []
    client_taskset = (["taskset", "-c", placement["redis_client_cpus"]]
                      if placement is not None else taskset)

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
        client_taskset + ["redis-benchmark", "-h", args.redis_host, "-p", str(args.redis_port),
                   "-n", "1000000", "-c", "50", "-t", "set,get", "-q"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )

    rb_t0 = time.monotonic()
    try:
        rb_out, rb_err = rb.communicate(timeout=args.duration + 120)
    except subprocess.TimeoutExpired:
        rb.kill()
        rb_out, rb_err = rb.communicate()
        sys.stderr.write("redis-benchmark timed out, killed\n")
    # redis-benchmark 的时长由 -n 决定，与 --duration 无关；它几乎总是早于 sysbench 结束。
    # 记录真实时长，报告才能如实写明"并发窗口"有多长，而不是默认两者都跑满 duration。
    # 注意: -n 是**每个测试项**的请求数，-t set,get 两项 => 合计 2e6 次，
    # 因此 T_r = 2e6 / redis_rps，随机器与调度器变化（区间估计见 README §5）。
    rb_elapsed = time.monotonic() - rb_t0

    # sysbench 自带 --time=args.duration，正好跑满 duration 秒。这里若用固定的
    # timeout=60，当 redis-benchmark 结束得早（团队早前记录约 8s，本仓未复现）时，
    # 等待窗口只剩 52s 左右，理论上够用但边界很窄；机器更快时 redis 结束得更早，
    # 窗口逼近 60s，一旦超时就会 kill sysbench，returncode 变成 -9，被下面判成
    # E_SYSBENCH，整轮 mixed 白跑。留足余量：duration + 60。
    try:
        sb_out, sb_err = sb.communicate(timeout=args.duration + 60)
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

    parsed = parse_redis_bench(rb_out)
    get_item = parsed["get"]
    set_item = parsed["set"]
    if get_item is None:
        sys.stderr.write(rb_out[-2000:])
        detail = "只解析到 SET 行" if set_item else "未解析到任何测试项"
        return fail("E_PARSE: no GET line in redis-benchmark output (%s); "
                    "redis_p50_us/throughput_eps are defined as GET values, "
                    "check redis-benchmark version and -t argument" % detail, 6)
    p50_ms, eps = get_item
    # SET 的数值不进入指标，但打出来供交叉核对：若 SET 与 GET 差异异常，
    # 说明 redis 侧写入路径才是瓶颈，报告里不能只写 GET。
    if set_item is not None:
        sys.stderr.write("redis-benchmark SET: eps=%.2f p50=%.3f ms (not a metric, cross-check only)\n"
                         % (set_item[1], set_item[0]))
    else:
        sys.stderr.write("redis-benchmark: no SET line parsed (is 'set' in -t?)\n")

    metrics = {
        # redis-benchmark -q 只提供 p50，不提供 p99；字段名如实标为 p50，不用 p50 冒充 p99。
        # 且只记录 **GET**（-t set,get 里 SET 那 1M 次不进入指标，原因见 §5 口径说明）。
        "redis_p50_us": round(p50_ms * 1000.0, 2),
        "throughput_eps": round(eps, 2),
        "ctx_switch_count": int(ctxt1 - ctxt0),
        "elapsed_s": round(elapsed, 2),
        "redis_elapsed_s": round(rb_elapsed, 2),
    }
    print(json.dumps(metrics, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
