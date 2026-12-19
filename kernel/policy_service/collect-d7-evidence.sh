#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
set -euo pipefail

if [[ "${1:-}" == "--help" ]]; then
    echo "Usage: sudo env ACE_ENABLE_REAL_SCX=1 SCX_BIN_DIR=/path/bin bash $0 CPUSET NEW_EVIDENCE_DIR"
    exit 0
fi
if [[ $# -ne 2 || "$EUID" -ne 0 || "${ACE_ENABLE_REAL_SCX:-}" != 1 ]]; then
    echo "BLOCKED: use --help and supply the verified P-core CPU list and a new evidence directory" >&2
    exit 2
fi

cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.."
cpuset="$1"
mkdir -- "$2"
export ACE_D7_EVIDENCE_DIR="$(realpath -- "$2")"
exec >"$ACE_D7_EVIDENCE_DIR/collector.log" 2>&1
status=BLOCKED
service_pid=
socket_dir=
finish() {
    local result=$?
    trap - EXIT
    set +e
    if [[ -n "$service_pid" ]]; then
        kill -TERM "$service_pid" 2>/dev/null
        wait "$service_pid"
    fi
    if [[ -n "$socket_dir" ]]; then
        rm -f -- "$ACE_POLICY_SOCK"
        rmdir -- "$socket_dir"
    fi
    printf 'status=%s\nexit_code=%s\nevidence=%s\n' "$status" "$result" "$ACE_D7_EVIDENCE_DIR" >"$ACE_D7_EVIDENCE_DIR/result.txt"
    exit "$result"
}
trap finish EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

export ACE_EXPECTED_KERNEL=6.12.119 ACE_ALLOW_OTHER_KERNELS=0
{
    date -Is
    git rev-parse HEAD
    cat /etc/os-release
    uname -r
    lscpu -e
    free -h
    grep -E '^(MemAvailable|SwapTotal|SwapFree):' /proc/meminfo
    stat -fc '%T' /sys/fs/cgroup
    echo "requested_cpuset=$cpuset"
    for file in /sys/devices/system/cpu/cpufreq/policy*/scaling_governor \
        /sys/devices/system/cpu/intel_pstate/no_turbo /sys/devices/system/cpu/cpufreq/boost; do
        if [[ -r "$file" ]]; then printf '%s=%s\n' "$file" "$(cat "$file")"; fi
    done
} >"$ACE_D7_EVIDENCE_DIR/host.txt"
if [[ "$(uname -r)" != 6.12.119* ]] ||
    ! grep -qi '^ID=.*openeuler' /etc/os-release ||
    ! grep -qi '^VERSION.*24\.03.*SP3' /etc/os-release; then
    echo "Expected openEuler 24.03-SP3 with kernel 6.12.119"
    exit 2
fi
if [[ "$(systemd-detect-virt)" != none ]]; then
    echo "Expected bare metal"
    exit 2
fi
[[ -r /sys/kernel/btf/vmlinux && "$(cat /sys/kernel/sched_ext/state)" == disabled ]]

socket_dir="$(mktemp -d /run/ace-d7.XXXXXXXX)"
export ACE_POLICY_SOCK="$socket_dir/policy.sock"
export ACE_POLICY_LOG="$ACE_D7_EVIDENCE_DIR/policy_service.log"
taskset -c "$cpuset" bash kernel/policy_service/run-scx.sh >"$ACE_D7_EVIDENCE_DIR/service.log" 2>&1 &
service_pid=$!
for ((attempt = 0; attempt < 50; attempt++)); do
    if [[ -S "$ACE_POLICY_SOCK" ]]; then break; fi
    kill -0 "$service_pid"
    sleep 0.1
done
[[ -S "$ACE_POLICY_SOCK" ]]

status=FAIL
taskset -c "$cpuset" bash kernel/policy_service/verify-d7-real.sh
kill -TERM "$service_pid"
wait "$service_pid"
service_pid=
[[ "$(cat /sys/kernel/sched_ext/state)" == disabled ]]
status=PASS
