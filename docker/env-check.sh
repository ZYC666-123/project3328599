#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Collect the environment fingerprint that must accompany every result set.
set -euo pipefail

OUT="${1:-env-fingerprint.json}"

python3 - "$OUT" <<'PY'
import json
import hashlib
import os
import platform
import subprocess
import sys
from datetime import datetime, timezone


def run(*cmd: str) -> str | None:
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
        return proc.stdout.strip() or None
    except Exception:
        return None


def read(path: str) -> str | None:
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.read().strip()
    except OSError:
        return None


def cpu_model() -> str | None:
    try:
        with open("/proc/cpuinfo", encoding="utf-8") as handle:
            for line in handle:
                if line.startswith("model name"):
                    return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return None


def sha256_file(path: str) -> str | None:
    try:
        digest = hashlib.sha256()
        with open(path, "rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()
    except OSError:
        return None


kernel_release = platform.release()
ldd_lines = (run("ldd", "--version") or "").splitlines()

data = {
    "collected_at": datetime.now(timezone.utc).isoformat(),
    "kernel": kernel_release,
    "kernel_config_sha256": sha256_file(f"/boot/config-{kernel_release}"),
    "machine": platform.machine(),
    "cpu_model": cpu_model(),
    "cpu_count": os.cpu_count(),
    "sched_ext_present": os.path.exists("/sys/kernel/sched_ext"),
    "sched_ext_state": read("/sys/kernel/sched_ext/state"),
    "btf_present": os.path.exists("/sys/kernel/btf/vmlinux"),
    "kvm_present": os.path.exists("/dev/kvm"),
    "glibc": ldd_lines[0] if ldd_lines else None,
    "python": platform.python_version(),
    "docker": run("docker", "--version"),
    "scx_loader": run("scx_loader", "--version"),
    "git_sha": run("git", "rev-parse", "--short", "HEAD"),
    "cpuset_hint": "0-15 (P cores)",
}

with open(sys.argv[1], "w", encoding="utf-8") as handle:
    json.dump(data, handle, indent=2, ensure_ascii=False)
print(sys.argv[1])
PY
