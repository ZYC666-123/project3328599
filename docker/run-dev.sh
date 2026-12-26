#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# L1 dev container: openEuler 24.03 userspace on the host's 6.12.x kernel.
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "$SCRIPT_DIR/.." && pwd)"

DOCKER_BIN="${DOCKER_BIN:-docker}"
IMG="${IMG:-ace-agent:dev}"
CPUSET="${CPUSET:-none}"
NAME="${NAME:-ace-dev}"
PRIVILEGED="${PRIVILEGED:-0}"
BUILD_IF_MISSING="${BUILD_IF_MISSING:-0}"

die() {
    echo "error: $*" >&2
    exit 1
}

command -v "$DOCKER_BIN" >/dev/null 2>&1 || die "Docker CLI not found: $DOCKER_BIN"
"$DOCKER_BIN" info >/dev/null 2>&1 || die "Docker daemon is unavailable; start Docker Desktop/service first"

if ! "$DOCKER_BIN" image inspect "$IMG" >/dev/null 2>&1; then
    if [[ "$BUILD_IF_MISSING" == "1" ]]; then
        echo "Image $IMG not found; building from $REPO_ROOT"
        "$DOCKER_BIN" build -f "$REPO_ROOT/docker/Dockerfile" -t "$IMG" "$REPO_ROOT"
    else
        die "image '$IMG' not found; run 'docker build -f docker/Dockerfile -t $IMG .' or set BUILD_IF_MISSING=1"
    fi
fi

if [[ "$PRIVILEGED" == 1 ]]; then
    case "$(uname -r)" in
        6.12.*) ;;
        *) echo "warning: L1 kernel integration reference is Linux 6.12.x" >&2 ;;
    esac
fi

ARGS=("$@")
if (( ${#ARGS[@]} == 0 )); then
    ARGS=(--help)
fi
# Accept the documented form: docker/run-dev.sh agentctl run ...
if [[ "${ARGS[0]}" == "agentctl" ]]; then
    ARGS=("${ARGS[@]:1}")
fi

# Short profile aliases are resolved inside the mounted repository.
for ((i = 0; i < ${#ARGS[@]}; i++)); do
    case "${ARGS[$i]}" in
        --profile) (( i + 1 < ${#ARGS[@]} )) || die "missing profile"; ((i+=1)); prefix="" ;;
        --profile=*) prefix="--profile=" ;;
        *) continue ;;
    esac
    profile="${ARGS[$i]#--profile=}"
    case "${profile%.yaml}" in
        l1|l2|l2-degraded|l3|l3-d7)
            ARGS[$i]="${prefix}config/profiles/${profile%.yaml}.yaml" ;;
    esac
done

RUN_ARGS=(run --rm)
TTY_ARGS=()
if [[ -t 0 && -t 1 ]]; then
    TTY_ARGS=(-it)
fi
RUN_ARGS+=("${TTY_ARGS[@]}")

if [[ "$PRIVILEGED" == 1 ]]; then
    RUN_ARGS+=(--privileged --cgroupns=host)
    for path in /sys/fs/cgroup /sys/kernel/sched_ext /sys/kernel/btf; do
        if [[ -d "$path" ]]; then
            RUN_ARGS+=(-v "$path:$path:ro")
        else
            echo "warning: missing host path $path" >&2
        fi
    done
fi

# A writable policy socket can change the host scheduler even without --privileged.
if [[ "${HOST_ACE:-0}" == 1 ]]; then
    [[ -S /run/ace/policy.sock && -d /var/lib/ace ]] || die "host policy socket or observer directory missing"
    RUN_ARGS+=(-v /run/ace:/run/ace:ro -v /var/lib/ace:/var/lib/ace:ro)
fi

if [[ -n "$CPUSET" && "$CPUSET" != "none" ]]; then
    RUN_ARGS+=(--cpuset-cpus="$CPUSET")
fi

if [[ "$PRIVILEGED" != 1 && "${HOST_ACE:-0}" != 1 ]]; then
    RUN_ARGS+=(--user "$(id -u):$(id -g)" --network none)
fi
RUN_ARGS+=(
    -e PYTHONPATH=/ace
    -v "$REPO_ROOT:/ace"
    -w /ace
    --name "$NAME"
)

exec "$DOCKER_BIN" "${RUN_ARGS[@]}" "$IMG" "${ARGS[@]}"
