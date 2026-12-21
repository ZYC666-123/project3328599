#!/usr/bin/env python3
"""Workload 结果发射器: 负责写单轮单负载 JSON。

两种模式:
  skeleton  不执行任何负载，输出 measured=false 的占位结构，仅供流程与格式验证。
  real      执行真实负载并记录实测值；依赖缺失或负载失败时以非 0 退出，绝不写伪数据。

依据: 团队仓 eval/README.md 数据格式 与 docs/methodology.md v0.2 第 4、8 节。
"""

import argparse
import json
import os
import subprocess
import sys
import time

# 各负载的指标字段，必须与 run_<workload>.py 的 real 输出键**完全一致**。
# 不一致会导致 skeleton 产物与 real 产物字段数不同：skeleton 能通过格式校验，
# 但校验不到新加的字段（例如 cpu_util_scope / cpu_busy_cores），格式缺陷被掩盖。
METRIC_FIELDS = {
    "latency": ["p50_us", "p99_us", "p999_us", "error_rate", "socket_timeout_count",
                "requests"],
    "throughput": ["duration_s", "cpu_util", "cpu_util_scope", "cpu_busy_cores",
                   "cpuset_cores", "total_cores", "jobs"],
    "mixed": ["redis_p50_us", "throughput_eps", "ctx_switch_count",
              "elapsed_s", "redis_elapsed_s"],
}


def now_iso(ts=None):
    """ISO8601 本地时间（带时区偏移）。ts=None 时取当前时刻。"""
    return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(ts))


def write_result(out_path, payload):
    out_dir = os.path.dirname(os.path.abspath(out_path))
    if out_dir and not os.path.isdir(out_dir):
        os.makedirs(out_dir)
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2, sort_keys=True)
        fh.write("\n")


def placement_extra(args):
    if not getattr(args, "server_cpus", "") and not getattr(args, "client_cpus", ""):
        return None
    return {
        "sysbench_cpus": args.cpuset,
        "redis_server_cpus": args.server_cpus,
        "redis_client_cpus": args.client_cpus,
    }


def skeleton_payload(args, command_hint):
    payload = {
        "schema_version": "0.2",
        "workload": args.workload,
        "rep": args.rep,
        "profile": args.profile,
        "baseline": args.baseline,
        "mode": "skeleton",
        "measured": False,
        "started_at": now_iso(),
        # 占位结构不执行任何负载，finished_at 与 elapsed_wall_s 一律 null，
        # 不拿"生成文件的时刻"冒充"测量结束时刻"——占位数据本来就不进报告，
        # 但字段语义必须与 real 一致，否则格式校验会放过一个语义漂移。
        "finished_at": None,
        "elapsed_wall_s": None,
        "duration_s": args.duration,
        "warmup_s": args.warmup,
        "cpuset": args.cpuset,
        "metrics": dict((k, None) for k in METRIC_FIELDS[args.workload]),
        "command": command_hint,
        "note": "skeleton placeholder; not a measurement; must not appear in the report",
    }
    extra = placement_extra(args)
    if extra is not None:
        payload["mixed_placement"] = extra
    return payload


def real_payload(args, command_hint, metrics, extra=None, t0=None, t1=None):
    payload = {
        "schema_version": "0.2",
        "workload": args.workload,
        "rep": args.rep,
        "profile": args.profile,
        "baseline": args.baseline,
        "mode": "real",
        "measured": True,
        # started_at 必须是**负载开始**的时刻。旧实现把 now_iso() 直接写在
        # payload 字面量里，而 payload 是在 run(cmd) 返回之后才构造的，于是
        # 这个字段记的是收工时刻——拿它对日志必然对不上，且看不出来。
        # 现在由 main() 在 run() 前后各取一次 time.time() 传进来。
        "started_at": now_iso(t0),
        "finished_at": now_iso(t1),
        # 墙钟总时长（含冷启动、预热、解析），与 metrics 里的稳态时长
        # （如 throughput.duration_s）不是同一个量，刻意不给它叫 duration_s。
        "elapsed_wall_s": (round(t1 - t0, 3)
                           if (t0 is not None and t1 is not None) else None),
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
    """写错误并返回退出码，供 main 直接 return。

    注意顺序：code 是退出码，msg 是错误文本，不能写反。
    """
    sys.stderr.write("%s (exit %d)\n" % (msg, code))
    return code


def main():
    ap = argparse.ArgumentParser(description="Emit one workload result JSON")
    ap.add_argument("--out", required=True)
    ap.add_argument("--workload", required=True, choices=sorted(METRIC_FIELDS))
    ap.add_argument("--rep", type=int, required=True)
    ap.add_argument("--profile", default="l2-bare")
    ap.add_argument("--baseline", default="a")
    ap.add_argument("--mode", default="skeleton", choices=["skeleton", "real"])
    ap.add_argument("--duration", type=int, default=60)
    ap.add_argument("--warmup", type=int, default=10)
    ap.add_argument("--cpuset", default="")
    ap.add_argument("--server-cpus", default="")
    ap.add_argument("--client-cpus", default="")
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
        # 用 4 而不是 3：3 的文档含义是"real 依赖缺失（profile 与机器形态不符 /
        # adaptive 缺 policy socket）"，指向环境形态问题；runner 文件丢失属
        # "负载依赖缺失"（E_DEPENDENCY 一族），归 4 才不会把排查引向错误方向。
        sys.stderr.write("E_RUNNER: %s not found\n" % runner)
        return 4

    cmd = [sys.executable, runner,
           "--duration", str(args.duration),
           "--warmup", str(args.warmup),
           "--cpuset", args.cpuset]
    if args.server_cpus or args.client_cpus:
        cmd += ["--server-cpus", args.server_cpus,
                "--client-cpus", args.client_cpus]
    # 计时点必须夹住 run()，不能放到 payload 构造处：后者在负载跑完之后，
    # 记下来的是结束时间。
    t0 = time.time()
    rc, out, err = run(cmd)
    t1 = time.time()
    if rc != 0:
        sys.stderr.write("workload %s failed (rc=%d)\n" % (args.workload, rc))
        return rc

    try:
        metrics = json.loads(out.strip().splitlines()[-1])
    except Exception as exc:
        sys.stderr.write("E_PARSE: cannot parse runner output: %s\n" % exc)
        sys.stderr.write(out[-1000:])
        return 5

    # 强制校验：real 的指标键必须与 METRIC_FIELDS 完全一致。
    # 理由是 skeleton 只能校验"占位结构里有这些键"，校验不到 real 是否会多出或缺少键。
    # 一旦 runner 增删字段而字段表没同步，skeleton 照样通过、real 却悄悄漂移，
    # 而验收第 6 条只看 measured，不会发现——这类漂移只能在这里拦。
    if not isinstance(metrics, dict):
        sys.stderr.write("E_SCHEMA: runner 输出不是 JSON 对象（%s）\n" % type(metrics).__name__)
        return 6
    expected = set(METRIC_FIELDS[args.workload])
    got = set(metrics)
    if expected != got:
        sys.stderr.write(
            "E_SCHEMA: metrics 键与 METRIC_FIELDS 不一致（workload=%s）\n"
            "  missing=%s\n  extra=%s\n"
            "  修法：同步 _emit.py 的 METRIC_FIELDS 与 run_%s.py 的 metrics 输出\n"
            % (args.workload, sorted(expected - got), sorted(got - expected),
               args.workload))
        return 6

    extra = placement_extra(args)
    payload = real_payload(args, " ".join(cmd), metrics,
                           extra={"mixed_placement": extra} if extra is not None else None,
                           t0=t0, t1=t1)
    write_result(args.out, payload)
    sys.stdout.write("  %-10s rep %s -> %s (measured)\n"
                     % (args.workload, args.rep, args.out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
