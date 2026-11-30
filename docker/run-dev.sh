#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# L1 dev container: openEuler 24.03 userspace on the host's 7.0 kernel.
set -euo pipefail

IMG="${IMG:-ace-agent:dev}"
CPUSET="${CPUSET:-0-15}"   # P cores only: 8 physical cores x HT (see docs/methodology.md)
NAME="${NAME:-ace-dev}"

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
