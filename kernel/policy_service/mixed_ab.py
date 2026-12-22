# SPDX-License-Identifier: Apache-2.0
"""Single-use mixed A/B diagnostic for the original L2 host. No formal samples."""
import argparse
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import subprocess as sp
import sys
import tempfile
import threading
import time
import zipfile

BASE = "9b9cf5fde78c39b78ed1694b2ca75fc7e09e8b08"
RUSTY = "/root/ace-scx-artifacts/v1.0.10/bin/scx_rusty"
PINS = {"scx_rusty": "a5ab133e84aa2da4f2736cc34379fb0febda69885582c25ab9bddecc945b0b90",
        "redis-benchmark": "a8ba01ab94ef2ec0f27873606734b8688bb15f845321aa957b44afbe156e377d"}
ALL, CLIENT = "0-15", "0-9,12-15"
SYS = Path("/sys/kernel/sched_ext")
ROOT = Path(__file__).resolve().parent
STALL = re.compile(r"runnable task stall|failed to run for|sched_ext.*(?:stall|watchdog|error)", re.I)


def require(ok, why):
    if not ok:
        raise RuntimeError(why)


def save(path, data):
    path.write_text(json.dumps(data, indent=2) + "\n")


def state():
    status = (SYS / "state").read_text().strip()
    try:
        ops = (SYS / "root/ops").read_text().strip()
    except FileNotFoundError:
        ops = ""
    return status, ops


def cpu_set(spec):
    """Accept only cpulists within the original P-core pool."""
    cpus = set()
    for part in spec.split(","):
        require(re.fullmatch(r"[0-9]+(?:-[0-9]+)?", part), "bad cpulist")
        ends = list(map(int, part.split("-")))
        require(0 <= ends[0] <= ends[-1] < 16, "outside 0-15")
        cpus.update(range(ends[0], ends[-1] + 1))
    return cpus


def placement(server, client, root=Path("/sys/devices/system/cpu")):
    if server is None and client is None:
        return {}
    require(server and client, "supply both CPU lists")
    left, right = cpu_set(server), cpu_set(client)
    require(left.isdisjoint(right), "overlapping CPUs")
    siblings = {}
    for n in sorted(left | right):
        path = root / ("cpu%d/topology/thread_siblings_list" % n)
        value = path.read_text().strip()
        group = cpu_set(value)
        require(n in group and group.isdisjoint(right if n in left else left),
                "invalid topology or shared SMT core")
        siblings[str(n)] = value
    return dict(server=server, client=client, siblings=siblings)


def workload_membership(pid, expected):
    lines = Path("/proc/%d/cgroup" % pid).read_text().splitlines()
    path = next((line[3:] for line in lines if line.startswith("0::")), "")
    require(path == expected or path.startswith(expected + "/"),
            "PID %d outside workload cgroup %s: %s" % (pid, expected, path))
    return path


def snapshot(plan, workload_cgroup=None):
    data = identity()
    if plan:
        data["placement"] = placement(plan["server"], plan["client"])
        if "background" in plan:
            require(cpu_set(plan["background"]).isdisjoint(cpu_set(plan["server"])),
                    "background overlaps server")
            require(plan["background"] == plan["client"], "background must use client pool")
            data["placement"]["background"] = plan["background"]
    if workload_cgroup is not None:
        data["workload_cgroup"] = workload_cgroup
        data["runner_cgroup"] = workload_membership(os.getpid(), workload_cgroup)
    return data


def recovery(folder, fingerprint, record):
    # Retry only the post-run readback, never a workload or a scheduler.
    for attempt in range(21):
        try:
            after = snapshot(fingerprint.get("placement"), fingerprint.get("workload_cgroup"))
            break
        except Exception as exc:
            record(readback_attempt=attempt + 1, failure=repr(exc))
            if str(exc) == "existing scx_ops_enable_helper" and attempt < 20:
                time.sleep(0.25)
                continue
            partial = dict(verified=False, error=repr(exc), attempts=attempt + 1)
            try:
                partial["state"] = state()
            except Exception as err:
                partial["state_error"] = repr(err)
            save(folder/"after.json", partial)
            raise
    save(folder/"after.json", after)
    require(after == fingerprint, "environment drift")


def check_processes(root=Path("/proc")):
    # Linux 6.12.119 scx_ops_enable() caches a static kthread_worker.
    # A matching comm alone is not evidence that a task is a kernel thread.
    for p in root.glob("[0-9]*/comm"):
        try:
            name = p.read_text().rstrip("\n")
            if name == "scx_ops_enable_helper":
                status = p.with_name("status").read_text().splitlines()
                flags = [line.split() for line in status if line.startswith("Kthread:")]
                if flags == [["Kthread:", "1"]]:
                    print("kernel helper retained:", p.parent.name, name, flush=True)
                    continue
        except FileNotFoundError:
            if not p.parent.exists():
                continue
            raise
        require(not name.startswith("scx_") and name not in
                ("redis-server", "nginx", "redis-benchmark", "sysbench"), "existing " + name)


def identity():
    require(os.geteuid() == 0 and os.uname().release.startswith("6.12.119"), "need L2 root 6.12.119")
    require("openEuler" in Path("/etc/os-release").read_text(), "wrong OS")
    require(set(range(16)) <= os.sched_getaffinity(0), "missing CPUs")
    require(state() == ("disabled", ""), "SCX busy")
    check_processes()
    for port in (80, 6379):
        with socket.socket() as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("127.0.0.1", port))
    tools = {}
    for name in ("scx_rusty", "redis-server", "redis-benchmark", "sysbench", "nginx", "taskset"):
        file = Path(RUSTY if name == "scx_rusty" else shutil.which(name) or "/missing")
        digest = hashlib.sha256(file.read_bytes()).hexdigest()
        require(os.access(file, os.X_OK) and digest == PINS.get(name, digest), "binary mismatch " + name)
        tools[name] = [str(file), digest]
    cpu = Path("/sys/devices/system/cpu")
    gov = {p.parent.parent.name: p.read_text().strip() for p in cpu.glob("cpu[0-9]*/cpufreq/scaling_governor")}
    turbo = (cpu / "intel_pstate/no_turbo").read_text().strip()
    require(turbo in ("0", "1") and all(gov.get("cpu%d" % i) == "performance" for i in range(16)),
            "need performance governor and Intel no_turbo")
    return dict(boot=Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
                source_base=BASE, kernel=os.uname().release, binaries=tools, governors=gov,
                no_turbo=turbo, scripts={p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                                       for p in [Path(__file__), ROOT/"cpu_placement.py", ROOT/"rusty_window.py"]},
                thp=Path("/sys/kernel/mm/transparent_hugepage/enabled").read_text().strip(),
                services=sp.run(["systemctl", "is-active", "irqbalance", "tuned", "ace-observer"],
                                stdout=sp.PIPE, text=True, timeout=5).stdout)


def kernel_lines(fd, out):
    for _ in range(512):
        try:
            line = os.read(fd, 65536).decode(errors="replace")
        except BlockingIOError:
            return
        require(line, "kernel log unavailable")
        out.write(line)
        require(not STALL.search(line), "kernel stall: " + line[:200])
    raise RuntimeError("kernel log backlog")


def drain_kernel(fd, out, errors):
    """Keep the dump after the first stall, including repeated stall records."""
    deadline = time.monotonic() + 3
    stall_seen = False
    while time.monotonic() < deadline:
        try:
            data = os.read(fd, 65536)
        except BlockingIOError:
            return
        except OSError as exc:
            if exc.errno != errno.EPIPE:
                raise
            # /dev/kmsg advances to the oldest available record on overrun.
            if "kernel log overrun" not in errors:
                errors.append("kernel log overrun")
            continue
        require(data, "kernel log unavailable during cleanup")
        line = data.decode(errors="replace")
        out.write(line)
        if not stall_seen and STALL.search(line):
            errors.append("kernel stall during drain: " + line[:200])
            stall_seen = True
    errors.append("kernel log drain timeout; evidence incomplete")


def check_policy(pair, b):
    require(pair in (("enabled", "rusty"), ("enabled", "scx_rusty")) if b
            else pair == ("disabled", ""), "unexpected sched_ext " + str(pair))


def check_mask(pid, mask):
    threads = list(Path("/proc/%s/task" % pid).glob("[0-9]*"))
    require(threads, "no live threads")
    for task in threads:
        line = next(x for x in (task/"status").read_text().splitlines() if x.startswith("Cpus_allowed_list:"))
        require(line.split()[-1] == mask, "wrong affinity " + str(task) + " " + line)


def stop(proc, sig=signal.SIGTERM):
    if proc.poll() is None:
        proc.send_signal(sig)
        try:
            proc.wait(timeout=3)
        except sp.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=3)
            raise RuntimeError("forced kill " + str(proc.pid))


def verify_samples(folder, pid, client, b, monitor_log, server_mask=ALL, client_mask=CLIENT):
    seen = set()
    for line in (folder/"window.jsonl").read_text().splitlines():
        item = json.loads(line)
        for t in item.get("threads", []):
            if t["pid"] in (pid, client):
                check_policy((item["state"], item["ops"] or ""), b)
                require(t["allowed"] == (client_mask if t["pid"] == client else server_mask), "sample mask")
                seen.add(t["pid"])
    require(seen == {pid, client}, "missing server/client samples")
    if b:
        require("mig=" in monitor_log.read_text(), "missing Rusty statistics")
def trial(folder, b, fd, fingerprint):
    plan = fingerprint.get("placement", {})
    server_mask, client_mask = plan.get("server", ALL), plan.get("client", CLIENT)
    background = plan.get("background", ALL)
    folder.mkdir()
    procs, errors = {}, []
    klog = (folder/"kernel.log").open("w", buffering=1)
    events = (folder/"state.jsonl").open("w", buffering=1)

    def record(**data):
        print(json.dumps(dict(ts_ns=time.time_ns(), **data)), file=events)

    readers = []

    def timed(name, pipe):
        with pipe, (folder/(name+".log")).open("wb") as raw, (folder/(name+".jsonl")).open("w") as times:
            while True:
                data = os.read(pipe.fileno(), 16384)
                if not data:
                    return
                print(json.dumps(dict(received_ns=time.time_ns(), text=data.decode(errors="replace"))),
                      file=times, flush=True)
                raw.write(data)
                raw.flush()

    def start(name, cmd):
        with (folder/(name+".log")).open("wb") as stream:
            p = sp.Popen(cmd, cwd=folder, stdout=sp.PIPE if name in ("rusty", "client") else stream,
                         stderr=sp.STDOUT, start_new_session=True)
        procs[name] = p
        if p.stdout is not None:
            thread = threading.Thread(target=timed, args=(name, p.stdout), daemon=True)
            thread.start()
            readers.append(thread)
        record(name=name, pid=p.pid, argv=cmd)
        return p

    def guard(registering=False):
        kernel_lines(fd, klog)
        pair = state()
        record(state=pair, rc={k: p.poll() for k, p in procs.items()})
        if "scheduler" in procs and not registering:
            require(pair[0] == "enabled", "Rusty disabled during mixed")
        if not registering:
            check_policy(pair, b and "scheduler" in procs)
        for name, p in procs.items():
            if name not in ("warmup", "sysbench", "client"):
                require(p.poll() is None, name + " exited")
            elif p.poll() is not None:
                require(p.returncode == 0, name + " failed")
        return pair

    def wait_until(test, seconds, registering=False):
        end = time.monotonic() + seconds
        while True:
            pair = guard(registering)
            if test(pair):
                return
            require(time.monotonic() < end, "timeout")
            time.sleep(0.1)

    def bound(name, *args):
        return start(name, ["taskset", "-c", {
            "server": server_mask, "client": client_mask,
            "sysbench": background, "warmup": background,
        }.get(name, ALL), *args])

    def ready(_):
        with socket.socket() as sock:
            sock.settimeout(0.1)
            return sock.connect_ex(("127.0.0.1", 6379)) == 0 and sock.getpeername()[1] == 6379

    turbo = Path("/sys/devices/system/cpu/intel_pstate/no_turbo")
    try:
        save(folder/"before.json", fingerprint)
        if fingerprint["no_turbo"] == "0":
            turbo.write_text("1")
        require(turbo.read_text().strip() == "1", "turbo still enabled")
        record(no_turbo=1)
        conf = folder/"nginx.conf"
        conf.write_text("worker_processes 1; daemon off; pid " + str(folder/"nginx.pid") +
                        "; events { worker_connections 1024; } http { access_log off; "
                        "server { listen 127.0.0.1:80; location / { return 200 'ACE diagnostic\\n'; } } }")
        bound("nginx", "nginx", "-c", str(conf))
        server = bound("server", "redis-server", "--bind", "127.0.0.1", "--port", "6379",
                       "--save", "", "--appendonly", "no", "--daemonize", "no", "--dir", str(folder))
        wait_until(ready, 5)
        check_mask(server.pid, server_mask)
        guard()
        if b:
            start("scheduler", [RUSTY])
            wait_until(lambda x: x[0] == "enabled" and x[1] in ("rusty", "scx_rusty"), 5, True)
            start("rusty", [RUSTY, "--monitor", "1"])
        start("sampler", [sys.executable, "-I", "-S", "-c",
                          "import sys;sys.path.insert(0,sys.argv.pop(1));import rusty_window;rusty_window.main()", str(ROOT),
                          "b" if b else "a", str(folder/"samples"), "--seconds", "215"])
        warm = bound("warmup", "sysbench", "cpu", "--time=10", "run")
        wait_until(lambda _: warm.poll() == 0, 20)
        sb = bound("sysbench", "sysbench", "cpu", "--time=60", "run")
        client = bound("client", "redis-benchmark", "-h", "127.0.0.1", "-p", "6379",
                       "-n", "1000000", "-c", "50", "-t", "set,get", "-q")
        time.sleep(0.1)
        guard()
        for proc, mask in [(client, client_mask), (server, server_mask), (sb, background)]:
            check_mask(proc.pid, mask)
            cgroup = fingerprint.get("workload_cgroup")
            if cgroup is not None:
                record(pid=proc.pid, verified_cgroup=workload_membership(proc.pid, cgroup))
            record(pid=proc.pid, verified_mask=mask)
        wait_until(lambda _: sb.poll() == client.poll() == 0, 180)
        readers[-1].join(timeout=1)
        raw = (folder/"client.log").read_text()
        for op in ("SET", "GET"):
            require(re.search(op + r": [\d.]+ requests per second, p50=[\d.]+ msec", raw), "missing " + op)
        verify_samples(folder/"samples", server.pid, client.pid, b, folder/"rusty.log",
                       server_mask, client_mask)
        if "background" in plan:
            validate_background(folder/"samples/window.jsonl", sb.pid, background)
        guard()
    except BaseException as exc:
        errors.append(repr(exc))
    finally:
        for key in ("client", "sysbench", "warmup", "sampler", "scheduler", "rusty", "server", "nginx"):
            if key in procs:
                try:
                    if key == "scheduler" and not errors and procs[key].poll() is not None:
                        errors.append("Rusty exited before requested stop")
                    record(stop_requested=key)
                except Exception as exc:
                    errors.append(repr(exc))
                try:
                    stop(procs[key])
                except Exception as exc:
                    errors.append(repr(exc))
        try:
            if fingerprint["no_turbo"] == "0":
                turbo.write_text("0")
            require(turbo.read_text().strip() == fingerprint["no_turbo"], "turbo restore failed")
        except Exception as exc:
            errors.append(repr(exc))
        try:
            recovery(folder, fingerprint, record)
        except Exception as exc:
            errors.append(repr(exc))
        finally:
            try:
                drain_kernel(fd, klog, errors)
            except Exception as exc:
                errors.append(repr(exc))
        for thread in readers:
            thread.join(timeout=2)
            if thread.is_alive():
                errors.append("log reader did not finish")
        record(cleanup={k:p.poll() for k,p in procs.items()}, errors=errors)
        events.close()
        klog.close()
        save(folder/"result.json", dict(formal=False, errors=errors))
    require(not errors, str(errors))


def validate_background(path, pid, mask):
    rows = [t for line in path.read_text().splitlines()
            for t in json.loads(line).get("threads", []) if t["pid"] == pid]
    require(rows and all(t["allowed"] == mask for t in rows), "missing or invalid sysbench mask")


def sequence(out, fd, fingerprint, result):
    plan = fingerprint.get("placement", {})
    if "background" in plan:
        for label in ("shared", "isolated"):
            target = dict(plan)
            if label == "shared":
                del target["background"]
            expected = dict(fingerprint, placement=target)
            require(snapshot(target, fingerprint.get("workload_cgroup")) == expected,
                    "changed environment")
            trial(out/label, False, fd, expected)
            result["completed"].append(label)
        result["status"] = "DIAGNOSTIC_ONLY"
        return
    for label in ("A", "B"):
        require(snapshot(fingerprint.get("placement"), fingerprint.get("workload_cgroup")) == fingerprint, "changed environment")
        print("mixed", label, flush=True)
        trial(out/label, label == "B", fd, fingerprint)
        result["completed"].append(label)
    result["status"] = "DIAGNOSTIC_ONLY"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", action="store_true")
    parser.add_argument("--check", action="store_true", help="preflight only (default)")
    parser.add_argument("--two-pool", action="store_true", help="compare sysbench masks under default scheduling")
    parser.add_argument("--server-cpus")
    parser.add_argument("--client-cpus")
    parser.add_argument("--workload-cgroup", help="verify cgroup v2 membership in a dedicated diagnostic scope")
    args = parser.parse_args()
    if args.workload_cgroup is not None:
        path = Path(args.workload_cgroup)
        require(path.is_absolute() and path != Path("/") and ".." not in path.parts
                and str(path) == args.workload_cgroup, "expected a canonical non-root cgroup path")
        require((Path("/sys/fs/cgroup") / str(path).lstrip("/") / "cpu.stat").is_file(),
                "workload cgroup is missing cpu.stat")
    require(not (args.check and args.run), "choose one mode")
    os.environ["PATH"] = "/usr/sbin:/usr/bin:/sbin:/bin"
    os.environ["LC_ALL"] = "C"
    os.umask(0o077)
    plan = placement(args.server_cpus, args.client_cpus)
    if args.two_pool:
        require(args.server_cpus == "0-7" and args.client_cpus == "8-15",
                "two-pool requires --server-cpus 0-7 --client-cpus 8-15")
        plan["background"] = plan["client"]
    fingerprint = snapshot(plan, args.workload_cgroup)
    fd = os.open("/dev/kmsg", os.O_RDONLY | os.O_NONBLOCK)
    os.lseek(fd, 0, os.SEEK_END)
    with open(os.devnull, "w") as sink:
        kernel_lines(fd, sink)
    if not args.run:
        print("Preflight only, no workload", json.dumps(fingerprint))
        os.close(fd)
        return
    import fcntl
    lock = os.open("/run/ace-mixed-ab.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    out = Path(tempfile.mkdtemp(prefix="ace-mixed-", dir="/var/tmp"))
    print(out, flush=True)
    result = dict(formal=False, status="BLOCKED", completed=[])
    def interrupt(*_):
        for signum in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            signal.signal(signum, signal.SIG_IGN)
        raise KeyboardInterrupt
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, interrupt)
    try:
        sequence(out, fd, fingerprint, result)
    except BaseException as exc:
        result["error"] = repr(exc)
    finally:
        os.close(fd)
        save(out/"series.json", result)
        with zipfile.ZipFile(str(out)+".zip", "x", zipfile.ZIP_DEFLATED) as z:
            for path in out.rglob("*"):
                if path.is_file() and not path.is_symlink():
                    z.write(path, str(path.relative_to(out)))
        print(result, str(out)+".zip")
    return int(result["status"] == "BLOCKED")


if __name__ == "__main__":
    sys.exit(main())

