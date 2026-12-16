#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
set -euo pipefail
src=${1:?pass the v1.0.10 scx checkout}
source ../scx/meson-options.sh
root=$(pwd)
stage=$(mktemp -d)
trap 'rm -rf -- "$stage"' EXIT
git -C "$src" archive v1.0.10 | tar -x -C "$stage"
cp scx_ace.c scx_ace.bpf.c "$stage/scheds/c/"
sed -i "/^foreach sched: c_scheds$/i c_scheds += ['scx_ace']" "$stage/scheds/c/meson.build"
cd "$stage"
meson setup build -Denable_rust=false "${scx_options[@]}"
meson compile -C build scx_ace
install -m 0755 build/scheds/c/scx_ace "$root/scx_ace"
