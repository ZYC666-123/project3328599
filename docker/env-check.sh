#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# D4 host preflight + reproducible environment fingerprint.
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "$SCRIPT_DIR/.." && pwd)"
STRICT=0
OUT="$REPO_ROOT/results/env-fingerprint.json"

usage() {
    cat <<'EOF'
Usage: bash docker/env-check.sh [--strict] [--output PATH]

Collects a machine-readable environment fingerprint and checks D4 prerequisites.
  default       Docker CLI/daemon and Python 3.11+ are required; kernel features warn.
  --strict      also require a 6.12.x host kernel, sched_ext, BTF and cgroup v2.
  --output PATH write JSON to PATH (relative paths are resolved from the repo root).
EOF
}

while (($#)); do
    case "$1" in
        --strict) STRICT=1; shift ;;
        --output|-o)
            (($# >= 2)) || { echo "error: --output requires a path" >&2; exit 2; }
            OUT="$2"; shift 2 ;;
        --help|-h) usage; exit 0 ;;
        --*)
            echo "error: unknown option: $1" >&2
            usage >&2
            exit 2 ;;
        *)
            OUT="$1"; shift ;;
    esac
done

command -v python3 >/dev/null 2>&1 || {
    echo "error: python3 is required to create the environment fingerprint" >&2
    exit 1
}

if [[ "$OUT" != /* ]]; then
    OUT="$REPO_ROOT/$OUT"
fi

python3 - "$REPO_ROOT" "$OUT" "$STRICT" <<'PY'
from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

repo_root = Path(sys.argv[1])
output_path = Path(sys.argv[2])
strict = sys.argv[3] == "1"


def command(*args: str) -> str | None:
    if not shutil.which(args[0]):
        return None
    try:
        result = subprocess.run(
            args, capture_output=True, text=True, timeout=8, check=False
        )
        if result.returncode != 0:
            return None
        return result.stdout.strip() or None
    except (OSError, subprocess.TimeoutExpired):
        return None


def read_text(path: str) -> str | None:
    try:
        return Path(path).read_text(encoding="utf-8").strip()
    except OSError:
        return None


def sha256_file(path: Path) -> str | None:
    try:
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()
    except OSError:
        return None


def cpu_model() -> str | None:
    try:
        for line in Path("/proc/cpuinfo").read_text(encoding="utf-8").splitlines():
            if line.startswith("model name"):
                return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return None


def add_check(name: str, ok: bool, detail: str, *, always: bool = False, strict_only: bool = False) -> None:
    if ok:
        status = "PASS"
    elif always or (strict and strict_only):
        status = "FAIL"
    else:
        status = "WARN"
    checks.append({"name": name, "status": status, "detail": detail})


kernel_release = platform.release()
python_ok = sys.version_info >= (3, 11)
docker_cli = shutil.which("docker")
docker_server = command("docker", "info", "--format", "{{.ServerVersion}}") if docker_cli else None
docker_cgroup = command("docker", "info", "--format", "{{.CgroupVersion}}") if docker_cli else None
docker_image = command("docker", "image", "inspect", "--format", "{{.Id}}", os.environ.get("IMG", "ace-agent:dev")) if docker_server else None
sched_ext = Path("/sys/kernel/sched_ext").exists()
btf = Path("/sys/kernel/btf/vmlinux").exists()
cgroup_v2 = Path("/sys/fs/cgroup/cgroup.controllers").exists()
cpu_count = os.cpu_count() or 0
allowed = sorted(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else None
scx_loader = command("scx_loader", "--version")
scx_simple = shutil.which("scx_simple")

checks = []
add_check(
    "python_3_11_plus",
    python_ok,
    f"Python {platform.python_version()} (project requires >=3.11)",
    always=True,
)
add_check(
    "docker_cli",
    docker_cli is not None,
    docker_cli or "Docker CLI not found",
    always=True,
)
add_check(
    "docker_daemon",
    docker_server is not None,
    f"Docker server {docker_server}" if docker_server else "Docker daemon unavailable; start Docker Desktop/service",
    always=True,
)
add_check(
    "host_kernel_6_12",
    kernel_release.startswith("6.12."),
    f"host kernel {kernel_release}; L1 reference is 6.12.x",
    strict_only=True,
)
add_check(
    "sched_ext",
    sched_ext,
    "/sys/kernel/sched_ext present" if sched_ext else "/sys/kernel/sched_ext missing",
    strict_only=True,
)
add_check(
    "kernel_btf",
    btf,
    "/sys/kernel/btf/vmlinux present" if btf else "BTF unavailable; CO-RE eBPF cannot load",
    strict_only=True,
)
add_check(
    "cgroup_v2",
    cgroup_v2,
    "cgroup v2 controllers present" if cgroup_v2 else "cgroup v2 controllers file missing",
    strict_only=True,
)
add_check(
    "cpu_count",
    allowed is not None and set(range(16)).issubset(allowed),
    f"reference CPUs 0-15 must be available to this process; allowed={allowed}",
    strict_only=True,
)

ldd = command("ldd", "--version")
glibc = ldd.splitlines()[0] if ldd else None
kernel_config = Path("/boot") / f"config-{kernel_release}"
git_sha = command("git", "-C", str(repo_root), "rev-parse", "--short", "HEAD")

data = {
    "schema_version": "1.0",
    "collected_at": datetime.now(timezone.utc).isoformat(),
    "strict": strict,
    "ready": all(item["status"] != "FAIL" for item in checks),
    "kernel": kernel_release,
    "kernel_config_sha256": sha256_file(kernel_config),
    "machine": platform.machine(),
    "cpu_model": cpu_model(),
    "cpu_count": cpu_count,
    "allowed_cpus": allowed,
    "sched_ext_present": sched_ext,
    "sched_ext_state": read_text("/sys/kernel/sched_ext/state"),
    "btf_present": btf,
    "cgroup_v2_present": cgroup_v2,
    "kvm_present": Path("/dev/kvm").exists(),
    "glibc": glibc,
    "python": platform.python_version(),
    "docker_cli": docker_cli,
    "docker_server": docker_server,
    "docker_cgroup_version": docker_cgroup,
    "docker_image": docker_image,
    "scx_loader": scx_loader,
    "scx_simple": scx_simple,
    "git_sha": git_sha,
    "cpuset_hint": "0-15 (reference machine only)",
    "checks": checks,
}

output_path.parent.mkdir(parents=True, exist_ok=True)
output_path.write_text(
    json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
)

for item in checks:
    print(f"[{item['status']}] {item['name']}: {item['detail']}")
print(f"\nD4 environment: {'READY' if data['ready'] else 'NOT READY'}")
print(f"Fingerprint: {output_path}")
sys.exit(0 if data["ready"] else 1)
PY
