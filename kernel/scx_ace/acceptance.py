# SPDX-License-Identifier: Apache-2.0
"""Run the #17 target-host sequence in an exclusive window."""
import argparse
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
SYSFS = Path("/sys/kernel/sched_ext")
PARAMS = {"slice_us": 8000, "preempt_us": 2000, "affinity": "llc"}


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def child_of(service, binary):
    children = set()
    for entry in Path(f"/proc/{service.pid}/task").glob("*/children"):
        try:
            children.update(entry.read_text().split())
        except FileNotFoundError:
            continue
    matches = []
    for pid in children:
        proc = Path("/proc") / pid
        if (proc / "exe").resolve() == binary:
            matches.append((int(pid), (proc / "cmdline").read_bytes().split(b"\0")[1:-1]))
    require(len(matches) == 1, "expected exactly one service-owned scx_ace process")
    return matches[0]


def run(args):
    out, package, scx_bin = args.output.resolve(), args.package.resolve(), args.scx_bin.resolve()
    out.mkdir(mode=0o700)
    phase = "BLOCKED"
    step = "preflight"
    result = {"status": phase}
    try:
        require(os.geteuid() == 0 and os.environ.get("ACE_ENABLE_REAL_SCX") == "1",
                "run with sudo and ACE_ENABLE_REAL_SCX=1")
        require(hasattr(os, "pidfd_open") and hasattr(signal, "pidfd_send_signal"),
                "Python with Linux pidfd support required")
        for name in ("manifest.txt", "SHA256SUMS"):
            (out / name).write_bytes((package / name).read_bytes())
        hashes = subprocess.check_output(["sha256sum", "scx_ace", "manifest.txt"], cwd=package)
        require((package / "SHA256SUMS").read_bytes() == hashes, "unexpected package manifest")
        revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
        require("project_commit=" + revision in (package / "manifest.txt").read_text().splitlines(),
                "package and acceptance checkout are different commits")
        step = "D7 simple/rusty"
        d7 = out / "d7"
        env = dict(os.environ, SCX_BIN_DIR=str(scx_bin), ACE_ENABLE_SCX_ACE="0")
        baseline = subprocess.run(["bash", "kernel/policy_service/collect-d7-evidence.sh",
                                   args.cpuset, str(d7)], env=env, cwd=ROOT)
        if (d7 / "result.txt").exists() and "status=FAIL" in (d7 / "result.txt").read_text().splitlines():
            phase = "FAIL"
        require(baseline.returncode == 0, "see d7/result.txt and d7/collector.log")
        require((SYSFS / "state").read_text().strip() == "disabled", "D7 did not detach")
        events = out / "events.jsonl"
        def record(**entry):
            with events.open("a") as stream:
                stream.write(json.dumps(dict(time=time.time(), **entry)) + "\n")

        with tempfile.TemporaryDirectory(prefix="ace17-", dir="/run") as tmp:
            private = Path(tmp)
            sock = private / "service.sock"
            ace = (package / "scx_ace").resolve(strict=True)
            for policy in ("scx_simple", "scx_rusty"):
                (private / policy).symlink_to((scx_bin / policy).resolve(strict=True))
            (private / "scx_ace").symlink_to(ace)
            def api(path, body=None):
                cmd = ["curl", "-fsS", "--max-time", "4", "--unix-socket", str(sock)]
                if body is not None:
                    cmd += ["-H", "Content-Type: application/json", "-d", json.dumps(body)]
                start = time.monotonic()
                data = json.loads(subprocess.check_output(cmd + ["http://localhost/" + path]))
                record(endpoint=path, request=body, response=data, elapsed_ms=(time.monotonic()-start)*1000)
                return data

            def status(policy, fallback=False):
                reply = api("status")
                state = (SYSFS / "state").read_text().strip()
                ops = (SYSFS / "root/ops").read_text().strip() if state == "enabled" else None
                record(state=state, ops=ops)
                expected = "enabled" if policy else "disabled"
                require(reply["state"] == state == expected and reply["ops"] == policy
                        and reply["fallback"] is fallback, "service/sysfs state mismatch")
                if policy:
                    require(ops in (policy, policy[4:]), "wrong sysfs ops")

            def apply(policy, params=None):
                reply = api("apply", {"policy": policy, "params": params or {}})
                require(reply["ok"] and 0 <= reply["switch_ms"] <= 3000, "apply failed or exceeded budget")
                status(policy)
                return reply

            def unload():
                require(api("unload", {})["ok"], "unload failed")
                status(None)

            step = "start private service"
            log = out / "service.log"
            command = ["taskset", "-c", args.cpuset, sys.executable, "kernel/policy_service/server.py",
                       "--transport", "unix", "--backend", "scx", "--enable-real-scx",
                       "--scx-bin-dir", str(private), "--socket", str(sock),
                       "--scx-log-dir", str(out / "scheduler-logs"), "--log-file", str(log)]
            with (out / "console.log").open("w") as console:
                service = subprocess.Popen(command, cwd=ROOT, stdout=console, stderr=console,
                                           env=dict(env, ACE_ENABLE_SCX_ACE="1"))
                try:
                    for _ in range(100):
                        if sock.is_socket() or service.poll() is not None:
                            break
                        time.sleep(0.05)
                    require(sock.is_socket() and service.poll() is None, "service unavailable")
                    phase = "FAIL"
                    step = "simple -> ace -> rusty -> ace -> simple -> unload"
                    require({"scx_simple", "scx_rusty", "scx_ace"} <= {p["name"] for p in api("policies")},
                            "incomplete policy catalog")
                    for p in ("scx_simple", "scx_ace", "scx_rusty", "scx_ace", "scx_simple"):
                        apply(p)
                    unload()
                    step = "non-default parameters"
                    apply("scx_ace", PARAMS)
                    first, argv = child_of(service, ace)
                    expected = [b"--slice-us", b"8000", b"--preempt-us", b"2000", b"--affinity", b"llc"]
                    require(argv == expected, "incorrect live loader arguments")
                    require(apply("scx_ace", PARAMS)["switch_ms"] == 0 and child_of(service, ace)[0] == first,
                            "identical configuration restarted process")
                    invalid = api("apply", {"policy": "scx_ace", "params": {"slice_us": 499}})
                    require(invalid.get("error", {}).get("code") == "E_PARAM", "invalid parameter accepted")
                    status("scx_ace")
                    step = "rollback"
                    # Only replace this service's private symlink, leaving installed binaries alone.
                    faulty = private / "failed-launch"
                    faulty.symlink_to("/usr/bin/false")
                    faulty.replace(private / "scx_rusty")
                    failure = api("apply", {"policy": "scx_rusty", "params": {}})
                    require(failure.get("error", {}).get("code") == "E_LOAD_FAIL", "expected load failure")
                    status("scx_ace")
                    restored, argv = child_of(service, ace)
                    require(restored != first and argv == expected, "rollback did not restore configuration")
                    record(original_pid=first, restored_pid=restored, argv=[s.decode() for s in argv])
                    step = "watchdog"
                    fd = os.pidfd_open(restored)
                    try:
                        require(child_of(service, ace) == (restored, expected), "owned child changed")
                        signal.pidfd_send_signal(fd, signal.SIGKILL)
                    finally:
                        os.close(fd)
                    for _ in range(60):
                        if "sched_ext fallback detected" in log.read_text():
                            break
                        time.sleep(0.05)
                    require("sched_ext fallback detected" in log.read_text(), "watchdog did not report exit")
                    status(None, fallback=True)
                    apply("scx_ace", PARAMS)
                    unload()
                finally:
                    service.terminate()
                    service.wait(timeout=8)
                require(service.returncode == 0, "service failed to stop cleanly")
                require((SYSFS / "state").read_text().strip() == "disabled", "scheduler still active")
        result = {"status": "PASS", "step": "complete"}
    except BaseException as exc:
        result = {"status": phase, "step": step, "reason": str(exc) or type(exc).__name__}
        raise
    finally:
        (out / "result.json").write_text(json.dumps(result, indent=2) + "\n")
        print(out / "result.json", result)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cpuset", required=True)
    for name in ("scx-bin", "package", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    def interrupted(signum, frame):
        raise KeyboardInterrupt(f"received signal {signum}")
    signal.signal(signal.SIGTERM, interrupted)
    run(parser.parse_args())
