#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# L1 dev container: openEuler 24.03 userspace on the host's 6.12 kernel.
set -euo pipefail

IMG="${IMG:-ace-agent:dev}"
CPUSET="${CPUSET:-0-15}"   # P cores only: 8 physical cores x HT (see docs/methodology.md)
NAME="${NAME:-ace-dev}"

HOST_KERNEL="$(uname -r)"
case "$HOST_KERNEL" in
    6.12.*) ;;
    *) echo "warning: L1 baseline is 6.12.x; host kernel is $HOST_KERNEL" >&2 ;;
esac

if [ ! -e /sys/kernel/sched_ext ]; then
    echo "warning: host has no /sys/kernel/sched_ext; mock/HTTP paths still work" >&2
fi
if [ ! -e /sys/kernel/btf/vmlinux ]; then
    echo "warning: host has no BTF; CO-RE eBPF will not work" >&2
fi

TTY_ARGS=()
if [ -t 0 ] && [ -t 1 ]; then
    TTY_ARGS=(-it)
fi

# 真实联调时按需追加：-v /run/ace:/run/ace -v /var/lib/ace:/var/lib/ace
exec docker run --rm "${TTY_ARGS[@]}" \
    --privileged \
    --cgroupns=host \
    -v /sys/kernel/sched_ext:/sys/kernel/sched_ext \
    -v /sys/fs/cgroup:/sys/fs/cgroup \
    -v /sys/kernel/btf:/sys/kernel/btf:ro \
    --ulimit memlock=-1 \
    --cpuset-cpus="$CPUSET" \
    -v "$PWD":/ace \
    -w /ace \
    --name "$NAME" \
    "$IMG" "$@"
