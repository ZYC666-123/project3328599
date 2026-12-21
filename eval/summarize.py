#!/usr/bin/env python3
"""环境指纹、原始数据合并与汇总。

子命令:
  fingerprint  采集本机内核 / 发行版 / BTF / sched_ext / CPU 拓扑 -> env-fingerprint.json
  merge        把单轮单负载的 part 落成 raw/rep-N.json（v0.5 §8 每 workload 一个目录）
  summary      跨轮次聚合 median / IQR -> summary.json

数据真实性约定:
  - 只有全部 part 均为 measured=true 时，汇总量才写入数值；否则 status=placeholder 且数值为 null。
  - 自适应运行的切换次数与退化标记取自 run-*/agent-summary.json（run-01、
    run-rep-<N>、run-rep-<N>-<workload> 等）（docs/interface.md §6.2），该文件缺失时
    字段置 null 并记录原因，不由本脚本推算或补造；存在 run-*/lifecycle.json 时
    同时校验 Agent 存活、退出码、validate 退出码与摘要门禁。

依据: 团队仓 eval/README.md 数据格式 与 docs/methodology.md v0.5 第 8 节。
"""

import argparse
import glob
import hashlib
import json
import os
import platform
import re
import shutil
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
    """线性插值分位数，兼容较老的 Python（不依赖 statistics.quantiles）。"""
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


def cpu_topology():
    """读取 lscpu 拓扑，用于报告核对绑核集合是否落在 P 核上。

    lscpu 的输出随 locale 变化（中文环境下键名为「型号名称」等），
    因此强制以 LC_ALL=C 运行，保证键名为英文，不受系统语言影响。
    """
    info = {}
    try:
        env = dict(os.environ)
        env["LC_ALL"] = "C"
        env["LANG"] = "C"
        out = subprocess.check_output(["lscpu"], stderr=subprocess.DEVNULL, env=env)
        text = out.decode("utf-8", "replace")
    except Exception:
        return info
    for line in text.splitlines():
        if ":" not in line:
            continue
        key, _, val = line.partition(":")
        key, val = key.strip(), val.strip()
        if key in ("Model name", "CPU(s)", "Thread(s) per core",
                   "Core(s) per socket", "Socket(s)", "NUMA node(s)"):
            info[key] = val
    return info


def glibc_version():
    """返回 ldd 首行（如 'ldd (GNU libc) 2.38'）。

    methodology v0.5 §8 要求 env-fingerprint.json 记录 glibc，跨机器对比时需要。
    """
    try:
        out = subprocess.check_output(["ldd", "--version"], stderr=subprocess.STDOUT)
        lines = out.decode("utf-8", "replace").splitlines()
        return lines[0].strip() if lines else None
    except Exception:
        return None


def virtualization():
    """systemd-detect-virt 的结果。'none' 表示裸机，是 L2-bare 的硬前提。"""
    try:
        out = subprocess.check_output(["systemd-detect-virt"], stderr=subprocess.DEVNULL)
        return out.decode("utf-8", "replace").strip() or "none"
    except Exception:
        return None


def meminfo():
    """读取 MemTotal / SwapTotal（methodology v0.5 §5 第 6 条要求 SwapUsed=0）。"""
    info = {}
    try:
        with open("/proc/meminfo", "r", encoding="utf-8") as fh:
            for line in fh:
                key, _, val = line.partition(":")
                if key in ("MemTotal", "SwapTotal"):
                    info[key] = val.strip()
    except Exception:
        pass
    return info


def gcc_version():
    """gcc 首行版本。编译器版本影响代码生成与构建耗时，必须与源码树一起固定。"""
    out = probe(["gcc", "--version"])
    if not out:
        return None
    return out.splitlines()[0].strip() or None


def run_text(cmd):
    """执行命令并返回首行文本，**不看退出码**。

    与 probe() 的区别：systemctl is-active 在 inactive 时返回 3，
    probe() 会因 check_output 抛异常而返回 None，把"未运行"和"没这个服务"
    混成一件事。这里两者分开：取不到输出才是 None。
    """
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True)
    except Exception:
        return None
    out = (proc.stdout or proc.stderr or "").strip()
    if not out:
        return None
    return out.splitlines()[0].strip() or None


def tool_version(cmd):
    """工具首行版本。None = 未安装或读不到版本（报告里照实写"-"）。"""
    out = probe(cmd)
    if not out:
        return None
    return out.splitlines()[0].strip() or None


def _is_elf(path):
    try:
        with open(path, "rb") as fh:
            return fh.read(4) == b"\x7fELF"
    except Exception:
        return False


def _path_executables(name):
    seen = set()
    for directory in (os.environ.get("PATH") or "").split(os.pathsep):
        path = os.path.join(directory or os.curdir, name)
        if path in seen:
            continue
        seen.add(path)
        if os.path.isfile(path) and os.access(path, os.X_OK):
            yield path


def resolve_real_binary(name, env_var=None):
    """Resolve the real executable, skipping command-wrapper scripts on PATH.

    Diagnostic collectors may prepend temporary wrapper scripts to PATH to log
    argv/affinity. Those scripts are not the measured tool and their own hash
    changes between runs, so prefer an explicit override or the first ELF
    candidate on PATH, falling back to the first executable candidate.
    """
    override = os.environ.get(env_var) if env_var else None
    if override and os.path.isfile(override) and os.access(override, os.X_OK):
        return override
    candidates = list(_path_executables(name))
    for path in candidates:
        if _is_elf(path):
            return path
    return candidates[0] if candidates else None


def _file_sha256_short(path, length=12):
    try:
        h = hashlib.sha256()
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
    except Exception:
        return None
    return "sha256:" + h.hexdigest()[:length]


def wrk2_version():
    """wrk2 版本：banner 版本行 + 真实二进制 sha256 前 12 位，两者都取。"""
    exe = resolve_real_binary("wrk2", "ACE_WRK2_BIN")
    banner = None
    if exe:
        try:
            proc = subprocess.run([exe, "--version"], capture_output=True, text=True)
            out = (proc.stdout or "") + "\n" + (proc.stderr or "")
            for line in out.splitlines():
                s = line.strip()
                if s and s.lower().startswith("wrk"):
                    banner = s[:120]
                    break
        except Exception:
            pass
    digest = _file_sha256_short(exe) if exe else None
    if banner and digest:
        return "%s; %s" % (banner, digest)
    return banner or digest


def resolve_scx_binary(policy="scx_rusty"):
    if not policy or policy in ("disabled", "adaptive"):
        policy = "scx_rusty"
    scx_dir = os.environ.get("SCX_BIN_DIR")
    if scx_dir:
        path = os.path.join(scx_dir, policy)
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return shutil.which(policy)


def scx_binary_info(policy="scx_rusty"):
    exe = resolve_scx_binary(policy)
    return {"path": exe, "sha256": _file_sha256_short(exe, 64) if exe else None}


def scx_version(policy="scx_rusty"):
    exe = resolve_scx_binary(policy)
    if not exe:
        return "not-installed"
    out = probe([exe, "--version"])
    if out:
        return out.splitlines()[0].strip() or out
    digest = _file_sha256_short(exe)
    return "present (%s; %s)" % (exe, digest) if digest else "present (%s)" % exe


def tool_versions():
    """影响测量结果的工具版本，逐项记录。

    只记内核与 gcc 不够：nginx / wrk2 / redis / sysbench 任何一个换了版本，
    A 与 B 之间的差异就可能来自工具而非调度器，而事后从数据里看不出来。
    wrk2 无 --version 时记录二进制 sha256 前 12 位；其余取不到就写 None，不猜、不填假值。
    """
    return {
        "nginx": tool_version(["nginx", "-v"]),
        "wrk2": wrk2_version(),
        "redis_server": tool_version(["redis-server", "-v"]),
        "redis_benchmark": tool_version(["redis-benchmark", "-v"]),
        "sysbench": tool_version(["sysbench", "--version"]),
        "make": tool_version(["make", "--version"]),
        "cpupower": tool_version(["cpupower", "--version"]),
    }


def active_nginx_conf(proc_root="/proc"):
    """Find the -c config path of the running nginx master process, if any."""
    candidates = []
    try:
        entries = os.listdir(proc_root)
    except Exception:
        return None
    for entry in entries:
        if not entry.isdigit():
            continue
        pid_dir = os.path.join(proc_root, entry)
        comm = _read_text(os.path.join(pid_dir, "comm")) or ""
        try:
            with open(os.path.join(pid_dir, "cmdline"), "rb") as fh:
                raw = fh.read()
        except Exception:
            continue
        if not raw:
            continue
        text = raw.replace(b"\x00", b" ").decode("utf-8", "replace").strip()
        if comm != "nginx" and "nginx" not in text:
            continue
        m = re.search(r"(?:^|\s)-c\s+(\S+)", text)
        if not m:
            continue
        conf = m.group(1).strip("'\"")
        if not os.path.isabs(conf):
            pm = re.search(r"(?:^|\s)-p\s+(\S+)", text)
            prefix = pm.group(1).strip("'\"") if pm else ""
            conf = os.path.join(prefix, conf) if prefix else conf
        if os.path.isfile(conf):
            score = 0 if "master process" in text else 1
            candidates.append((score, conf))
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0])
    return candidates[0][1]


def nginx_config(proc_root="/proc"):
    """nginx 实际生效配置的证据。

    Prefer the running master's -c config (diagnostic harness may start nginx
    with a private config); fall back to the default nginx -T output.
    """
    active_conf = active_nginx_conf(proc_root)
    exe = resolve_real_binary("nginx") or "nginx"
    cmd = [exe, "-T"]
    if active_conf:
        cmd.extend(["-c", active_conf])
    text = probe(cmd)
    config_path = active_conf
    if not text:
        config_path = config_path or "/etc/nginx/nginx.conf"
        text = _read_text(config_path)
    worker = None
    sha = None
    if text:
        m = re.search(r"^\s*worker_processes\s+([A-Za-z0-9_]+)\s*;", text, re.M)
        if m:
            worker = m.group(1)
        sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return {"worker_processes": worker, "config_sha256": sha,
            "config_path": config_path if text else None}


def system_state():
    """影响测量、但本脚本**不改变**的三项系统状态。

    irqbalance 会在核间搬中断、tuned profile 可能改写 CPUfreq/EPP、
    透明大页改变内存页行为——三者都会让延迟/吞吐多一个事后说不清的分量。
    是否关闭属"测量条件变更"，需团队确认，所以这里只留证据、不动系统。
    """
    thp_raw = _read_text("/sys/kernel/mm/transparent_hugepage/enabled") or ""
    # 内容形如 "always [madvise] never"，方括号里才是当前生效值
    m = re.search(r"\[([a-z]+)\]", thp_raw)
    tuned = run_text(["tuned-adm", "active"])
    if tuned and ":" in tuned:
        tuned = tuned.split(":", 1)[1].strip()
    return {
        "irqbalance_active": run_text(["systemctl", "is-active", "irqbalance"]),
        "tuned_profile": tuned or _read_text("/etc/tuned/active_profile"),
        "thp_enabled": m.group(1) if m else (thp_raw or None),
    }


def build_tree_info():
    """固定源码树的证据：源码文件数 + 内容哈希。

    哈希只覆盖源码文件（.c/.h/.mk/.sh 与 Makefile），不含 .o 与可执行文件，
    否则每构建一次哈希就变，无法证明多轮跑的是同一棵树。
    """
    path = os.environ.get("ACE_BUILD_TREE", "/usr/src/ace-build-tree")
    info = {"path": path, "files": None, "source_sha256": None, "note": None}
    if not os.path.isdir(path):
        info["note"] = "not found"
        return info
    exts = (".c", ".h", ".mk", ".sh")
    targets = []
    for root, dirs, names in os.walk(path):
        dirs[:] = [d for d in dirs if d not in ("obj", ".git")]
        for name in names:
            if name == "Makefile" or name.endswith(exts):
                targets.append(os.path.join(root, name))
    targets.sort()
    digest = hashlib.sha256()
    for p in targets:
        digest.update(os.path.relpath(p, path).encode("utf-8"))
        digest.update(b"\0")
        try:
            with open(p, "rb") as fh:
                digest.update(fh.read())
        except Exception:
            digest.update(b"<unreadable>")
        digest.update(b"\0")
    info["files"] = len(targets)
    info["source_sha256"] = digest.hexdigest()
    return info


def p_core_proof():
    """P/E 核证据：lscpu -e 逐 CPU 频点 + sysfs thread_siblings_list。

    本函数只采集原始输出，不做 P/E 归类：同构 / 大小核 / 超线程三种拓扑的判定规则不同，
    归类结论交由报告按 lscpu 实际输出下判断，避免脚本给出看似精确实则错误的标注。
    """
    env = dict(os.environ)
    env["LC_ALL"] = "C"
    env["LANG"] = "C"
    lscpu_e = None
    try:
        out = subprocess.check_output(
            ["lscpu", "-e=CPU,CORE,SOCKET,NODE,MAXMHZ,MINMHZ"],
            stderr=subprocess.DEVNULL, env=env)
        lscpu_e = out.decode("utf-8", "replace").strip().splitlines()
    except Exception:
        lscpu_e = None
    siblings = {}
    for cpu in range(os.cpu_count() or 0):
        p = "/sys/devices/system/cpu/cpu%d/topology/thread_siblings_list" % cpu
        try:
            with open(p, "r", encoding="utf-8") as fh:
                siblings[str(cpu)] = fh.read().strip()
        except Exception:
            continue
    return {"lscpu_e": lscpu_e, "thread_siblings_list": siblings}


def _read_text(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return fh.read().strip()
    except Exception:
        return None


def parse_cpulist(text):
    """'0-15,20,22-23' -> [0..15, 20, 22, 23]；无法解析的片段跳过。"""
    out = []
    if not text:
        return out
    for part in text.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            try:
                a, b = int(a), int(b)
            except ValueError:
                continue
            if 0 <= a <= b:
                out.extend(range(a, b + 1))
        else:
            try:
                out.append(int(part))
            except ValueError:
                continue
    return sorted(set(out))


def compress_cpulist(nums):
    """[0..15, 20] -> '0-15,20'（taskset / docker --cpuset-cpus 接受的写法）。"""
    nums = sorted(set(int(n) for n in nums))
    if not nums:
        return ""
    spans, start, prev = [], nums[0], nums[0]
    for n in nums[1:]:
        if n == prev + 1:
            prev = n
            continue
        spans.append("%d-%d" % (start, prev) if prev > start else str(start))
        start = prev = n
    spans.append("%d-%d" % (start, prev) if prev > start else str(start))
    return ",".join(spans)


def mixed_placement_doc(sysbench_cpus, server_cpus, client_cpus):
    """规范化 mixed 分核布局配置；未提供分核参数时返回 None。"""
    if not server_cpus and not client_cpus:
        return None
    return {
        "sysbench_cpus": compress_cpulist(parse_cpulist(sysbench_cpus)),
        "redis_server_cpus": compress_cpulist(parse_cpulist(server_cpus)),
        "redis_client_cpus": compress_cpulist(parse_cpulist(client_cpus)),
    }


def _cpu_max_freq_khz(cpu):
    for pat in ("cpuinfo_max_freq", "scaling_max_freq"):
        v = _read_text("/sys/devices/system/cpu/cpu%d/cpufreq/%s" % (cpu, pat))
        if v:
            try:
                return int(v)
            except ValueError:
                pass
    return None


def detect_p_cores():
    """确定本机 P 核全集（评测绑核用）。

    为什么必须探测而不是写死：methodology §2 的 `0-15` 是 **B 开发机**
    （i9-14900HX，8 P 核 × HT + 16 E 核）的实测值，只对那台机器成立。
    绑核一旦落到 E 核或错误核上，`duration_s` / `cpu_util` / `p99` 全部跟着变，
    整批数据与 B 的不可比，且事后无法从数据本身看出错在哪。

    判定顺序（前者优先，越靠前越权威）：
      1. `/sys/devices/cpu_core/cpus` —— Intel hybrid PMU 暴露的 P 核列表
      2. cpufreq `cpuinfo_max_freq` 分簇 —— 取最高频簇（P 核通常显著高于 E 核）
      3. `lscpu -e` 的 MAXMHZ 分簇 —— cpufreq 不可用时的兜底
      4. 全部 CPU —— 同构机型（AMD / 无大小核），本就没有 P/E 之分

    返回 dict；`source="undetermined"` 表示无法确定，调用方必须拒绝继续，不得猜。
    """
    total = os.cpu_count() or 0
    info = {
        "total_cpus": total,
        "cpuset": "",
        "cores": [],
        "count": 0,
        "source": "undetermined",
        "topology": "unknown",
        "evidence": {},
        "note": "",
    }
    if total <= 0:
        info["note"] = "os.cpu_count() 不可用"
        return info

    # 1. Intel hybrid PMU：最权威，能直接区分 P/E
    p_text = _read_text("/sys/devices/cpu_core/cpus")
    e_text = _read_text("/sys/devices/cpu_atom/cpus")
    if p_text:
        cores = parse_cpulist(p_text)
        if cores:
            info.update({
                "cores": cores,
                "cpuset": compress_cpulist(cores),
                "count": len(cores),
                "source": "cpu_core_pmu",
                "topology": "hybrid" if e_text else "uniform",
            })
            info["evidence"]["cpu_core_cpus"] = p_text
            if e_text:
                info["evidence"]["cpu_atom_cpus"] = e_text
            info["note"] = ("P 核全集取自 /sys/devices/cpu_core/cpus"
                            "（Intel hybrid PMU），E 核未纳入")
            return info

    # 2. cpufreq 频率分簇
    freqs = {}
    for cpu in range(total):
        f = _cpu_max_freq_khz(cpu)
        if f:
            freqs[cpu] = f
    if len(freqs) == total:
        top = max(freqs.values())
        # 容差 5%：同型号 P 核之间会有几十 MHz 差异，P/E 差距通常在 20% 以上
        cores = sorted(c for c, f in freqs.items() if f >= top * 0.95)
        clusters = {}
        for c, f in freqs.items():
            clusters.setdefault(f, []).append(c)
        info.update({
            "cores": cores,
            "cpuset": compress_cpulist(cores),
            "count": len(cores),
            "source": "cpufreq_max_freq",
            "topology": "uniform" if len(cores) == total else "hybrid",
        })
        info["evidence"]["freq_clusters_khz"] = dict(
            (str(k), compress_cpulist(v)) for k, v in sorted(clusters.items(), reverse=True))
        if len(cores) == total:
            info["note"] = "各 CPU 最高频一致，判定为同构机型，绑全部核"
        else:
            info["note"] = ("按最高频分簇取 P 核（阈值 %.1f%% × 最高频）" % 95.0)
        return info

    # 3. lscpu MAXMHZ 兜底
    try:
        env = dict(os.environ)
        env["LC_ALL"] = "C"
        env["LANG"] = "C"
        out = subprocess.check_output(["lscpu", "-e=CPU,MAXMHZ"],
                                      stderr=subprocess.DEVNULL, env=env)
        rows = []
        for line in out.decode("utf-8", "replace").strip().splitlines()[1:]:
            cols = line.split()
            if len(cols) < 2:
                continue
            try:
                rows.append((int(cols[0]), float(cols[1])))
            except ValueError:
                continue
        if rows:
            top = max(f for _, f in rows)
            cores = sorted(c for c, f in rows if f >= top * 0.95)
            info.update({
                "cores": cores,
                "cpuset": compress_cpulist(cores),
                "count": len(cores),
                "source": "lscpu_maxmhz",
                "topology": "uniform" if len(cores) == len(rows) else "hybrid",
            })
            info["evidence"]["lscpu_maxmhz"] = ["%d:%g" % (c, f) for c, f in rows]
            info["note"] = "cpufreq 不可用，按 lscpu MAXMHZ 分簇"
            return info
    except Exception:
        pass

    # 4. 同构兜底：拿不到任何 P/E 证据时绑全部核，并在 note 里说清楚
    cores = list(range(total))
    info.update({
        "cores": cores,
        "cpuset": compress_cpulist(cores),
        "count": total,
        "source": "all_cpus_fallback",
        "topology": "uniform",
        "note": "未取到 P/E 证据（无 cpu_core PMU、无 cpufreq、lscpu 失败），"
                "按同构机型绑全部核；若本机确为大小核架构，此结果不可用",
    })
    return info


def cmd_cpuset(args):
    """输出本机 P 核全集。stdout 第一行即 taskset 可直接用的 cpuset。"""
    info = detect_p_cores()
    if args.json:
        sys.stdout.write(json.dumps(info, ensure_ascii=False, indent=2) + "\n")
        return 0 if info["cpuset"] else 2
    if not info["cpuset"]:
        sys.stderr.write("E_CPUSET: 无法确定 P 核全集（%s）\n" % info.get("note"))
        return 2
    sys.stdout.write(info["cpuset"] + "\n")
    sys.stderr.write("cpuset=%s (%d/%d 核) source=%s topology=%s\n"
                     % (info["cpuset"], info["count"], info["total_cpus"],
                        info["source"], info["topology"]))
    if args.expect:
        want = sorted(parse_cpulist(args.expect))
        if want != info["cores"]:
            sys.stderr.write(
                "E_CPUSET_MISMATCH: 期望 %s，本机实测 %s。\n"
                "  methodology §2 的 %s 是 B 开发机的值，本机拓扑不同，"
                "必须以实测为准；如确认要覆盖，用 --cpuset 显式指定。\n"
                % (args.expect, info["cpuset"], args.expect))
            return 4
    return 0


def cmd_fingerprint(args):
    # 评测只在 Linux 上有意义；非 Linux 运行（例如在 Windows 上校验流程）时
    # 内核版本与发行版一律置为 unsupported，避免把无关环境的值当成真实指纹。
    on_linux = sys.platform.startswith("linux")
    kernel = platform.release() if on_linux else "unsupported"
    distro = None
    if on_linux:
        try:
            with open("/etc/os-release", "r", encoding="utf-8") as fh:
                for line in fh:
                    if line.startswith("PRETTY_NAME="):
                        distro = line.split("=", 1)[1].strip().strip('"')
        except Exception:
            pass
    else:
        distro = "unsupported"

    if not on_linux:
        sys.stdout.write("  [warn] not running on Linux: fingerprint marked unsupported, "
                         "data produced here must not be reported\n")

    btf = os.path.exists("/sys/kernel/btf/vmlinux")
    # 与 eval/run_all.sh 的状态检查共用同一可覆盖目录，便于无特权单测；
    # 生产默认仍是真实 sched_ext sysfs。
    scx_dir = os.environ.get("ACE_SCHED_EXT_DIR", "/sys/kernel/sched_ext")
    scx_state_path = os.path.join(scx_dir, "state")
    scx_state = None
    if os.path.exists(scx_state_path):
        try:
            with open(scx_state_path, "r", encoding="utf-8") as fh:
                scx_state = fh.read().strip()
        except Exception:
            scx_state = "unreadable"
    scx_ops = None
    scx_ops_path = os.path.join(scx_dir, "root", "ops")
    if os.path.exists(scx_ops_path):
        try:
            with open(scx_ops_path, "r", encoding="utf-8") as fh:
                scx_ops = fh.read().strip()
        except Exception:
            scx_ops = "unreadable"

    governor = None
    gov_path = "/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor"
    if os.path.exists(gov_path):
        try:
            with open(gov_path, "r", encoding="utf-8") as fh:
                governor = fh.read().strip()
        except Exception:
            pass

    turbo = None
    turbo_path = "/sys/devices/system/cpu/intel_pstate/no_turbo"
    if os.path.exists(turbo_path):
        try:
            with open(turbo_path, "r", encoding="utf-8") as fh:
                turbo = "off" if fh.read().strip() == "1" else "on"
        except Exception:
            pass

    # 期望值：methodology v0.5 §5 要求的固定变量。与上面的实际观测值分开记录，
    # 便于 applied=partial 时直接定位差异（是环境不提供该接口，还是设置未生效）。
    expected = {
        "cpu_governor": "performance",
        "cpu_turbo": "off",
        "cpuset": args.cpuset,
    }
    # 两类差异分开记：unavailable=环境不提供该接口（AMD 机无 no_turbo、虚机无 cpufreq），
    # mismatch=接口存在但值不符合要求。前者不可通过设置修复，后者说明设置未生效。
    unavailable = []
    mismatch = []
    if governor is None:
        unavailable.append("cpu_governor: 无 /sys/devices/system/cpu/cpu0/cpufreq/ 接口")
    elif governor != expected["cpu_governor"]:
        mismatch.append("cpu_governor: 实际 %s，要求 %s" % (governor, expected["cpu_governor"]))
    if turbo is None:
        # intel_pstate 不存在属正常情形（AMD 或 intel_pstate=disable），不算失败。
        unavailable.append("cpu_turbo: 无 /sys/devices/system/cpu/intel_pstate/no_turbo 接口")
    elif turbo != expected["cpu_turbo"]:
        mismatch.append("cpu_turbo: 实际 %s，要求 %s" % (turbo, expected["cpu_turbo"]))

    # 绑核自证：methodology §2 的 0-15 是 B 开发机的值，本机必须实测。
    # 这里把探测结果与来源一并写进指纹，报告可直接引用，不必反推。
    _cp = detect_p_cores()
    _cp_match = None
    if args.cpuset:
        _cp_match = sorted(parse_cpulist(args.cpuset)) == _cp["cores"]
        if _cp_match is False:
            sys.stdout.write(
                "  [warn] cpuset=%s 与本机实测 P 核全集 %s 不一致；"
                "若本机确为大小核架构，这份数据的绑核口径与探测结论矛盾\n"
                % (args.cpuset, _cp["cpuset"] or "-"))

    policy_or_adaptive = getattr(args, "policy", None)
    target_policy = getattr(args, "target_policy", None)
    if target_policy is None:
        if policy_or_adaptive == "adaptive":
            target_policy = "adaptive"
        elif policy_or_adaptive and policy_or_adaptive.startswith("b-"):
            target_policy = policy_or_adaptive[2:]
        elif args.baseline in ("a", "c"):
            target_policy = "disabled"

    data = {
        "schema_version": "0.2",
        "kernel": kernel,
        "distro": distro,
        "arch": platform.machine(),
        "glibc": glibc_version(),
        "virtualization": virtualization(),
        "mem_total": meminfo().get("MemTotal"),
        "swap_total": meminfo().get("SwapTotal"),
        "cpu_count_logical": os.cpu_count(),
        "cpu_topology": cpu_topology(),
        "btf_vmlinux": btf,
        "sched_ext_state": scx_state,
        "sched_ext_ops": scx_ops,
        "target_policy": target_policy,
        "cpu_governor": governor,
        "cpu_turbo": turbo,
        "expected_fixed_vars": expected,
        "fixed_vars_unavailable": unavailable,
        "fixed_vars_mismatch": mismatch,
        "scx_version": scx_version(target_policy),
        "scx_binary": scx_binary_info(target_policy),
        "gcc_version": gcc_version(),
        # 以下四组是**增量字段**（不改动上面任何已有键），用于回答"两次开机之间
        # 环境有没有变"。内核启动参数、各压测工具版本、nginx 生效配置、干扰项
        # 状态，任何一项变了，A 与 B 的差异就不再只能归给调度器。
        "kernel_cmdline": _read_text("/proc/cmdline"),
        "tool_versions": tool_versions(),
        "nginx_config": nginx_config(),
        "system_state": system_state(),
        "build_tree": build_tree_info(),
        "p_core_proof": p_core_proof(),
        # 绑核自证：探测来源 + 结果 + 与传入 --cpuset 是否一致。
        # 报告里必须能回答"这 16 个核是怎么定的"，否则与照抄 0-15 无法区分。
        "cpuset_proof": _cp,
        "cpuset_source": _cp.get("source"),
        "cpuset_matches_detected": _cp_match,
        "profile": args.profile,
        "baseline": args.baseline,
        "appendix": bool(getattr(args, "appendix", 0) or args.baseline == "c"),
        # 目录名 <policy-or-adaptive> 段的实际值（a-eevdf / b-scx_rusty / adaptive…），
        # 让指纹能自证该目录属于哪条基线，不必反推目录名。
        "policy_or_adaptive": policy_or_adaptive,
        "reps": args.reps,
        "mode": args.mode,
        "cpuset": args.cpuset,
        "mixed_placement": mixed_placement_doc(
            args.cpuset, getattr(args, "server_cpus", ""),
            getattr(args, "client_cpus", "")),
        "methodology": "team-repo docs/methodology.md v0.5",
    }
    write_json(args.out, data)
    sys.stdout.write("  fingerprint -> %s (kernel=%s, distro=%s, sched_ext=%s, cpuset=%s)\n"
                     % (args.out, kernel, distro, scx_state, args.cpuset))
    tree = data["build_tree"]
    sys.stdout.write("  build tree: %s (files=%s, sha256=%s)\n"
                     % (tree["path"], tree["files"],
                        (tree["source_sha256"] or "-")[:16]))
    sys.stdout.write("  gcc: %s\n" % (data["gcc_version"] or "-"))
    _ss = data.get("system_state") or {}
    _nc = data.get("nginx_config") or {}
    sys.stdout.write("  irqbalance=%s tuned=%s thp=%s\n"
                     % (_ss.get("irqbalance_active") or "-",
                        _ss.get("tuned_profile") or "-",
                        _ss.get("thp_enabled") or "-"))
    if _nc.get("worker_processes") or _nc.get("config_sha256"):
        sys.stdout.write("  nginx worker_processes=%s conf_sha256=%s\n"
                         % (_nc.get("worker_processes") or "-",
                            (_nc.get("config_sha256") or "-")[:12]))
    # 告警只出现在这里（写进日志即可），不改退出码：这些项不阻断采集，
    # 但报告里必须能查出"当时的干扰项是什么状态"。
    if _ss.get("irqbalance_active") == "active":
        sys.stdout.write("  [warn] irqbalance 在跑: 中断会在核间搬移，"
                         "延迟尾部多一个说不清的分量\n")
    if (_ss.get("thp_enabled") or "") == "always":
        sys.stdout.write("  [warn] 透明大页=always: 内存分配路径与 madvise 模式不同\n")
    for item in unavailable:
        sys.stdout.write("  [info] 固定变量接口不可用 — %s\n" % item)
    for item in mismatch:
        sys.stdout.write("  [warn] 固定变量不符合要求 — %s\n" % item)
    return 0


def cmd_merge(args):
    """把单轮单负载的 part 落成 raw/rep-<N>.json。

    methodology v0.5 §8 改为每个 workload 一个结果目录，merge 不再跨 workload 合并：
    parts/rep-<N>.json 里只有一个 workload。旧布局（parts/rep-<N>-<wl>.json，三个
    workload 混在一个目录）仍兼容，合并结果多几个 workloads key，layout 字段注明来源。
    """
    single = os.path.join(args.dir, "parts", "rep-%s.json" % args.rep)
    layout = "single-workload"
    if os.path.exists(single):
        docs = [read_json(single)]
    else:
        pattern = os.path.join(args.dir, "parts", "rep-%s-*.json" % args.rep)
        docs = [read_json(p) for p in sorted(glob.glob(pattern))]
        layout = "legacy-multi-workload"
    if not docs:
        sys.stderr.write("no parts for rep %s in %s\n" % (args.rep, args.dir))
        return 2
    measured = all(d.get("measured") is True for d in docs)
    merged = {
        "schema_version": "0.2",
        "rep": int(args.rep),
        "profile": docs[0].get("profile"),
        "baseline": docs[0].get("baseline"),
        "mode": docs[0].get("mode"),
        "cpuset": docs[0].get("cpuset"),
        "measured": measured,
        "workloads": dict((d["workload"], d) for d in docs),
        "layout": layout,
        "note": "from %d part file(s)" % len(docs),
    }
    out = os.path.join(args.dir, "raw", "rep-%s.json" % args.rep)
    write_json(out, merged)
    sys.stdout.write("  rep %s -> %s (%d workload(s), measured=%s)\n"
                     % (args.rep, out, len(docs), measured))
    return 0


def load_agent_summary(result_dir):
    """读取 B 侧 agent-summary.json（docs/interface.md §6.2）。

    返回 (doc, note)。文件不存在时返回 (None, reason)，由调用方把字段置 null，
    不推算、不猜测。
    """
    path = None
    for cand in (os.path.join(result_dir, "agent-summary.json"),
                 os.path.join(result_dir, "run-01", "agent-summary.json")):
        if os.path.exists(cand):
            path = cand
            break
    if path is None:
        return None, "agent-summary.json not found; adaptive metrics unavailable"
    try:
        return read_json(path), "read from %s" % os.path.basename(path)
    except Exception as exc:
        return None, "agent-summary.json unreadable: %s" % exc


def _round_item_from_doc(name, doc):
    """把一份 agent-summary.json 压成汇总需要的单轮记录（docs/interface.md §6.2）。"""
    dq = doc.get("data_quality") or {}
    return {
        "round": name,
        "found": True,
        "schema_version": doc.get("schema_version"),
        "windows": doc.get("windows"),
        "requested_windows": dq.get("requested_windows"),
        "decisions": doc.get("decisions"),
        "applied": doc.get("applied"),
        "failed": doc.get("failed"),
        "rollbacks": doc.get("rollbacks"),
        "degraded": doc.get("degraded"),
        "verdict": dq.get("verdict"),
        "reasons": dq.get("reasons"),
        "reportable": dq.get("reportable"),
    }


def _attach_lifecycle(item, round_dir):
    """附加 harness 写入的 run-*/lifecycle.json（旧布局没有该文件时跳过）。"""
    path = os.path.join(round_dir, "lifecycle.json")
    if not os.path.exists(path):
        return item
    try:
        lc = read_json(path)
    except Exception as exc:
        lc = {"round_status": "invalid",
              "invalid_reasons": ["lifecycle.json unreadable: %s" % exc]}
    item["lifecycle_found"] = True
    item["lifecycle_status"] = lc.get("round_status")
    item["agent_alive_at_workload_end"] = lc.get("agent_alive_at_workload_end")
    item["agent_exit_code"] = lc.get("agent_exit_code")
    item["agent_exit_status"] = lc.get("exit_status")
    item["validate_decisions_exit_code"] = lc.get("validate_decisions_exit_code")
    item["lifecycle_invalid_reasons"] = lc.get("invalid_reasons") or []
    return item


def scan_agent_rounds(result_dir):
    """扫描 run-*/agent-summary.json，产出 #20 P0-3 要求的每轮字段。

    轮次目录名兼容 run-01（interface 示例）、run-rep-<N>（旧本仓）与
    run-rep-<N>-<workload>（#20 P0-1）；只有含 agent-summary.json 或
    decisions.jsonl 的 run-* 目录才算一个轮次目录，无关的 run-* 目录不计。
    每轮一个目录是 methodology v0.5 §8 与 issue #20 P0-1 的布局。摘要缺失的
    轮次如实记 found=false，不推算、不补造；lifecycle.json 若存在则一并读取。
    """
    rounds = []
    for d in sorted(glob.glob(os.path.join(result_dir, "run-*"))):
        if not os.path.isdir(d):
            continue
        name = os.path.basename(d)
        path = os.path.join(d, "agent-summary.json")
        if not os.path.exists(path):
            if not os.path.exists(os.path.join(d, "decisions.jsonl")):
                continue
            item = {"round": name, "found": False}
        else:
            try:
                item = _round_item_from_doc(name, read_json(path))
            except Exception as exc:
                item = {"round": name, "found": False, "error": str(exc)}
        rounds.append(_attach_lifecycle(item, d))
    return rounds


def judge_round(item):
    """判定单轮能否并入完整样本，返回原因列表（空列表=可并入）。

    判据来自 docs/interface.md §6.2 与 issue #20 P0-1，本函数只做机械比对，
    不改阈值：schema 必须 0.2、reportable=true、failed=0、degraded=false；
    显式传入 --steps 时 windows 必须等于 requested_windows；harness 计划性
    SIGTERM 停止的轮次 requested_windows=null，不按窗口预算比对，由
    lifecycle.json 校验存活、退出码、validate 与按实际窗口计的覆盖率。
    存在 lifecycle.json 时还要求 workload 结束时 Agent 存活、Agent 退出码
    为 0、validate decisions 退出码为 0。
    """
    reasons = []
    if not item.get("found"):
        reasons.append("agent-summary.json missing or unreadable")
    else:
        if item.get("schema_version") != "0.2":
            reasons.append("schema_version=%s（需 0.2，旧摘要不得当完整样本）"
                           % item.get("schema_version"))
        if item.get("reportable") is not True:
            reasons.append("data_quality.reportable=%s" % item.get("reportable"))
        if item.get("failed"):
            reasons.append("failed=%s" % item.get("failed"))
        if item.get("degraded") is True:
            reasons.append("degraded=true")
        requested, windows = item.get("requested_windows"), item.get("windows")
        if isinstance(requested, int) and isinstance(windows, int):
            if windows < requested:
                reasons.append("windows %d < requested %d（提前停止）"
                               % (windows, requested))
            elif windows != requested:
                reasons.append("windows %d != requested %d" % (windows, requested))
    if item.get("lifecycle_found"):
        lc_reasons = item.get("lifecycle_invalid_reasons") or []
        for reason in lc_reasons:
            text = "lifecycle: %s" % reason
            if text not in reasons:
                reasons.append(text)
        if item.get("lifecycle_status") != "ok" and not lc_reasons:
            reasons.append("lifecycle: round_status=%s" % item.get("lifecycle_status"))
    return reasons


def cmd_summary(args):
    files = sorted(glob.glob(os.path.join(args.dir, "raw", "rep-*.json")))
    if not files:
        sys.stderr.write("no raw/rep-*.json in %s\n" % args.dir)
        return 2
    docs = [read_json(p) for p in files]
    measured = all(d.get("measured") is True for d in docs)

    # adaptive 轮次若 lifecycle/摘要判定 invalid，对应 rep 不进入性能均值。
    adaptive_invalid_reps = set()
    if getattr(args, "adaptive", 0):
        for item in scan_agent_rounds(args.dir):
            if judge_round(item):
                name = item.get("round") or ""
                if name.startswith("run-rep-"):
                    num = name[len("run-rep-"):].split("-", 1)[0]
                    if num.isdigit():
                        adaptive_invalid_reps.add(int(num))

    # 分两路收：数值进 buckets 做 median/IQR，非数值（口径标记类，如
    # cpu_util_scope="system-wide"）进 labels 原样保留。不能把非数值丢进 buckets：
    # 它会被 numeric 过滤掉，变成一个 median=null / n=0 的空桶，"system-wide" 这个
    # 口径标注就彻底消失，报告里再也看不出 cpu_util 是全机口径还是进程口径。
    # 旧采集值 "system" 在汇总时统一归一为 "system-wide"（与 methodology v0.5 §4.3 一致）。
    buckets = {}
    labels = {}
    seen = set()
    for doc in docs:
        if adaptive_invalid_reps:
            try:
                if int(doc.get("rep")) in adaptive_invalid_reps:
                    continue
            except (TypeError, ValueError):
                pass
        for wl_name, wl in doc.get("workloads", {}).items():
            for key, val in wl.get("metrics", {}).items():
                mkey = "%s.%s" % (wl_name, key)
                seen.add(mkey)
                if val is None:
                    continue
                if isinstance(val, bool) or not isinstance(val, (int, float)):
                    if mkey == "throughput.cpu_util_scope" and val == "system":
                        val = "system-wide"
                    labels[mkey] = val
                    continue
                buckets.setdefault(mkey, []).append(val)

    metrics = {}
    # 分流规则与其边界（注释必须与实际行为一致，否则读代码的人会误判产物）：
    #   real    数值进 buckets -> median/IQR；非数值的口径标记进 labels -> metric_labels。
    #   skeleton 所有指标值都是 None，上面的 `if val is None: continue` 在进 labels
    #            之前就跳过了，键只留在 seen 里，于是以空桶（median=null / n=0）落在
    #            metrics，而 metric_labels 是 {}。
    # 也就是说"口径标记只出现在 metric_labels"只在 real 且值非 None 时成立；
    # skeleton 下它既不进 buckets 也不进 labels，只保住键名（格式校验要键集合完整）。
    # 由此推论（实测确认，别写反）：skeleton 的 metrics 比 real **多**出那几个口径
    # 标记键——real 里它们被移进 metric_labels 后就不再出现在 metrics。所以两个模式
    # 的 metrics 键集合并不相同；空桶只表示"无数据"，不表示"值为空"。
    for key in sorted(seen - set(labels)):
        values = buckets.get(key) or []
        if measured and values:
            metrics[key] = {
                "median": median(values),
                "iqr": iqr(values),
                "n": len(values),
                "values": values,
            }
        else:
            metrics[key] = {"median": None, "iqr": None, "n": 0, "values": []}

    # 自适应指标: 只从 run-*/agent-summary.json 取，不自行推算。
    switch_count = None
    degradation_rate = None
    degraded = None
    failed = None
    agent_note = "not adaptive"
    reportable = None
    reportable_unverified = False
    # 与团队仓 summary 同名的 4 个摘要字段（agent_reportable 见下方 data 组装）。
    # 团队版从结果目录根的 agent-summary.json 直读；本仓按每轮 run-*/agent-summary.json
    # 聚合：所有已找到轮次取值一致才填该值，不一致时 schema 置 null、verdict 置 "mixed"。
    agent_summary_schema = None
    agent_data_quality = None
    agent_data_quality_reasons = None
    rounds = []
    invalid_rounds = []
    valid_rounds = []
    if getattr(args, "adaptive", 0):
        rounds = scan_agent_rounds(args.dir)
        if not rounds:
            # 兼容旧布局：摘要直接放在结果目录根下（单份）。写入 note 说明来源，
            # 避免与每轮摘要静默混淆。
            doc, note = load_agent_summary(args.dir)
            if doc is not None:
                rounds = [_round_item_from_doc("legacy", doc)]
                agent_note = "%s（旧布局：根目录或 run-01，非每轮摘要）" % note
            else:
                agent_note = note
        if rounds:
            for item in rounds:
                item["invalid_reasons"] = judge_round(item)
                if item["invalid_reasons"]:
                    invalid_rounds.append(item["round"])
            found = [r for r in rounds if r.get("found")]
            valid_rounds = [r for r in found if not r.get("invalid_reasons")]
            rounds_note = ("run-*/agent-summary.json: %d 轮，可并入 %d 轮"
                           % (len(rounds), len(valid_rounds)))
            # 不能直接覆盖 agent_note：旧布局（根目录 / run-01）的说明会丢，
            # 读者就看不出这份摘要是"每轮一份"还是"整轮一份"。
            if agent_note and agent_note != "not adaptive":
                agent_note = "%s；%s" % (agent_note, rounds_note)
            else:
                agent_note = rounds_note
            if valid_rounds:
                switch_count = sum(int(r.get("applied") or 0) for r in valid_rounds)
                failed = sum(int(r.get("failed") or 0) for r in valid_rounds)
                degraded = any(r.get("degraded") is True for r in valid_rounds)
                decisions = sum(int(r.get("decisions") or 0) for r in valid_rounds)
                if decisions > 0:
                    degradation_rate = round(failed / float(decisions), 6)
                schemas = set(r.get("schema_version") for r in valid_rounds
                              if r.get("schema_version") is not None)
                if len(schemas) == 1:
                    agent_summary_schema = schemas.pop()
                verdicts = set(r.get("verdict") for r in valid_rounds
                               if r.get("verdict") is not None)
                if len(verdicts) == 1:
                    agent_data_quality = verdicts.pop()
                elif verdicts:
                    agent_data_quality = "mixed"
                merged_reasons = []
                for r in valid_rounds:
                    for reason in (r.get("reasons") or []):
                        if reason not in merged_reasons:
                            merged_reasons.append(reason)
                agent_data_quality_reasons = merged_reasons or None
            elif found:
                switch_count = 0
                failed = 0
                degraded = False
                degradation_rate = None
                agent_data_quality_reasons = None
            # docs/interface.md §6：decisions.jsonl 通过 validate（退出码 0）是第三条件。
            # 未传入（未找到日志或未执行校验）时不判 true，标 unverified。
            decisions_valid = getattr(args, "decisions_valid", None)
            if decisions_valid is None:
                reportable = False
                reportable_unverified = True
                agent_note = ("%s；decisions.jsonl 未校验，reportable 置 false"
                              % agent_note)
            else:
                reportable = (not invalid_rounds and decisions_valid == 0
                              and degraded is not True)
        else:
            # --adaptive 1 是"本轮跑了自适应"的明确声明。声明了却没有摘要文件，
            # 等于判据无从校验，不能返回 null 让引用方自行解释，一律置 false。
            reportable = False
            reportable_unverified = True

    # 目录内只有一个 workload（v0.5 §8）；旧布局合并三个时按实际列出，不猜。
    wl_in_raw = sorted({w for d in docs for w in (d.get("workloads") or {})})
    workload = getattr(args, "workload", None) or (wl_in_raw[0] if len(wl_in_raw) == 1 else None)

    data = {
        "schema_version": "0.2",
        "status": "measured" if measured else "placeholder",
        "measured": measured,
        "workload": workload,
        "workloads_in_raw": wl_in_raw,
        "profile": docs[0].get("profile"),
        "baseline": docs[0].get("baseline"),
        "appendix": bool(getattr(args, "appendix", 0)
                         or docs[0].get("baseline") == "c"),
        "cpuset": getattr(args, "cpuset", None),
        "mixed_placement": mixed_placement_doc(
            getattr(args, "cpuset", ""), getattr(args, "server_cpus", ""),
            getattr(args, "client_cpus", "")),
        "fixed_vars": {
            "applied": getattr(args, "fixed_applied", None),
            "notes": getattr(args, "fixed_notes", None),
        },
        "reps_expected": args.reps,
        "reps_found": len(files),
        "reps_excluded_invalid": sorted(adaptive_invalid_reps),
        "metrics": metrics,
        # 口径标记（非观测量）：如 throughput.cpu_util_scope="system-wide"。
        # 单独放这里，不进 metrics，避免被当成可聚合的数值指标。
        "metric_labels": labels,
        "switch_count": switch_count,
        "degradation_rate": degradation_rate,
        "degraded": degraded,
        "failed": failed,
        "reportable": reportable,
        "reportable_unverified": reportable_unverified,
        "agent_summary_note": agent_note,
        # issue #20 P0-3：每轮摘要的聚合视图，回答"几轮、几轮可并入、哪几轮无效"。
        "agent_rounds": len(rounds),
        "agent_rounds_found": sum(1 for r in rounds if r.get("found")),
        "agent_rounds_valid": len(valid_rounds),
        "agent_windows": sum(int(r.get("windows") or 0) for r in valid_rounds),
        "agent_decisions": sum(int(r.get("decisions") or 0) for r in valid_rounds),
        "agent_applied": switch_count,
        "agent_rollbacks": sum(int(r.get("rollbacks") or 0) for r in valid_rounds),
        "agent_summary_schema": agent_summary_schema,
        "agent_data_quality": agent_data_quality,
        "agent_data_quality_reasons": agent_data_quality_reasons,
        "agent_reportable": reportable,
        "agent_invalid_rounds": invalid_rounds,
        "agent_round_details": rounds,
        "methodology": "team-repo docs/methodology.md v0.5 §8",
        "note": ("placeholder values are null; never cite them as results" if not measured
                 else "produced from measured raw files"),
    }
    out = os.path.join(args.dir, "summary.json")
    write_json(out, data)
    sys.stdout.write("  summary -> %s (status=%s, reps=%d, switch_count=%s)\n"
                     % (out, data["status"], len(files), switch_count))
    return 0


def main():
    ap = argparse.ArgumentParser(description="Eval summarizer")
    sub = ap.add_subparsers(dest="cmd")

    p1 = sub.add_parser("fingerprint")
    p1.add_argument("--out", required=True)
    p1.add_argument("--profile", default="l2-bare")
    p1.add_argument("--baseline", default="a")
    p1.add_argument("--reps", type=int, default=5)
    p1.add_argument("--mode", default="skeleton")
    p1.add_argument("--cpuset", default="")
    p1.add_argument("--server-cpus", default="")
    p1.add_argument("--client-cpus", default="")
    p1.add_argument("--policy", default=None,
                    help="目录名 <policy-or-adaptive> 段，如 a-eevdf / b-scx_rusty / adaptive")
    p1.add_argument("--target-policy", default=None,
                    help="本基线目标调度器：disabled / b 的 --policy / adaptive")
    p1.add_argument("--appendix", type=int, default=0,
                    help="1=仅兼容性附录（baseline c 自动置 1），不得与主数据合并")

    p2 = sub.add_parser("merge")
    p2.add_argument("--dir", required=True)
    p2.add_argument("--rep", required=True)

    p3 = sub.add_parser("summary")
    p3.add_argument("--dir", required=True)
    p3.add_argument("--reps", type=int, default=5)
    p3.add_argument("--adaptive", type=int, default=0)
    p3.add_argument("--cpuset", default=None)
    p3.add_argument("--server-cpus", default="")
    p3.add_argument("--client-cpus", default="")
    p3.add_argument("--fixed-applied", default=None)
    p3.add_argument("--fixed-notes", default=None)
    # docs/interface.md §6：decisions.jsonl 通过 validate 时传 0，未执行则不传。
    p3.add_argument("--decisions-valid", type=int, default=None)
    p3.add_argument("--workload", default=None,
                    help="本目录的 workload 名（latency/throughput/mixed）")
    p3.add_argument("--appendix", type=int, default=0,
                    help="1=仅兼容性附录（baseline c 自动置 1），不得与主数据合并")

    # cpuset: 探测本机 P 核全集。methodology §2 的 0-15 只适用于 B 开发机，
    # 绑核必须按本机拓扑实测，这个子命令就是给它用的入口。
    p0 = sub.add_parser("cpuset")
    p0.add_argument("--json", action="store_true", help="输出完整探测证据")
    p0.add_argument("--expect", default=None,
                    help="期望 cpuset（如 0-15）；与实测不符时退出码 4")

    args = ap.parse_args()
    if args.cmd == "cpuset":
        return cmd_cpuset(args)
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
