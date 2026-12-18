#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
set -euo pipefail
if [[ $# != 2 ]]; then echo "Usage: bash package.sh SCX_SOURCE NEW_PACKAGE_DIR" >&2; exit 2; fi
src=$(realpath -- "$1")
mkdir -m 0755 -- "$2"
out=$(realpath -- "$2")
cd "$(dirname "$0")"
make -B SCX_SRC="$src"
./scx_ace --help
install -m 0755 scx_ace "$out/scx_ace"
{
    echo "project_commit=$(git rev-parse HEAD)"
    echo "scx_source_commit=$(git -C "$src" rev-parse 'v1.0.10^{commit}')"
    echo "scx_tag=v1.0.10"
    echo "kernel=$(uname -r)"
    echo "arch=$(uname -m)"
    echo "build_time=$(date -u +%FT%TZ)"
    cat /etc/os-release
    git status --short -- .
    sha256sum scx_ace.c scx_ace.bpf.c build.sh Makefile
    echo "scx_offline=${SCX_OFFLINE:-0}"
    sha256sum ../scx/meson-options.sh
    if [[ "${SCX_OFFLINE:-0}" == 1 ]]; then
        sha256sum "$SCX_LIBBPF_A" "$SCX_LIBBPF_H/bpf/libbpf.h" "$SCX_BPFTOOL"
    fi
    clang --version
    meson --version
} >"$out/manifest.txt"
(cd "$out" && sha256sum scx_ace manifest.txt > SHA256SUMS && sha256sum -c SHA256SUMS)
