#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Build the pinned upstream sched_ext v1.0.10 binaries used by ACE.
set -euo pipefail

TAG="v1.0.10"
REPO_URL="https://github.com/sched-ext/scx.git"
PINNED_SHA="c0d26f97df64b1074a2533c3a3af21a11cc47aff"
EXPECTED_KERNEL="${ACE_EXPECTED_KERNEL:-6.12.119}"
WORK_DIR="${SCX_WORK_DIR:-${HOME}/src/scx-${TAG}}"

usage() {
  echo "Usage: bash build-scx-v1.0.10.sh [--lavd-only]"
}

lavd_only=0
case "${1:-}" in
  "") ;;
  --help|-h) usage; exit 0 ;;
  --lavd-only) lavd_only=1; shift ;;
  *) usage >&2; exit 2 ;;
esac
[[ $# -eq 0 ]] || { usage >&2; exit 2; }

if (( lavd_only )); then
  OUT_DIR="${SCX_OUT_DIR:-${HOME}/ace-scx-artifacts/${TAG}-lavd}"
else
  OUT_DIR="${SCX_OUT_DIR:-${HOME}/ace-scx-artifacts/${TAG}}"
fi

fail() {
  echo "ERROR: $*" >&2
  exit 1
}

source "$(dirname "$0")/meson-options.sh"
KERNEL="$(uname -r)"
case "$KERNEL" in
  "${EXPECTED_KERNEL}"*) ;;
  *) fail "expected kernel ${EXPECTED_KERNEL}*, found ${KERNEL}; build on the L2-bare 6.12.119 host, not the OVA" ;;
esac

[[ -r /sys/kernel/btf/vmlinux ]] || fail "/sys/kernel/btf/vmlinux is missing"
for cmd in git meson clang cargo rustc pkg-config sha256sum; do
  command -v "$cmd" >/dev/null 2>&1 || fail "missing build dependency: $cmd"
done

if [[ -e "$WORK_DIR" ]]; then
  [[ -d "$WORK_DIR/.git" ]] || fail "$WORK_DIR exists but is not a git checkout"
  ACTUAL_TAG="$(git -C "$WORK_DIR" describe --tags --exact-match 2>/dev/null || true)"
  [[ "$ACTUAL_TAG" == "$TAG" ]] || fail "$WORK_DIR is not checked out at $TAG (found ${ACTUAL_TAG:-untagged})"
else
  [[ "${SCX_OFFLINE:-0}" != 1 ]] || fail "offline checkout missing: $WORK_DIR (need v1.0.10 tag)"
  mkdir -p "$(dirname "$WORK_DIR")"
  git clone --depth 1 --branch "$TAG" "$REPO_URL" "$WORK_DIR"
fi

ACTUAL_TAG="$(git -C "$WORK_DIR" describe --tags --exact-match)"
[[ "$ACTUAL_TAG" == "$TAG" ]] || fail "expected $TAG, found $ACTUAL_TAG"
SOURCE_SHA="$(git -C "$WORK_DIR" rev-parse HEAD)"
if (( lavd_only )); then
  [[ "$SOURCE_SHA" == "$PINNED_SHA" ]] || fail "unexpected source commit for $TAG: $SOURCE_SHA"
  [[ -z "$(git -C "$WORK_DIR" status --porcelain --untracked-files=no)" ]] ||
    fail "tracked SCX sources have local changes"
fi

mkdir -p "$OUT_DIR/bin"
OUT_DIR="$(cd "$OUT_DIR" && pwd)"
WORK_DIR="$(cd "$WORK_DIR" && pwd)"
cd "$WORK_DIR"

build=build
if [[ "${SCX_OFFLINE:-0}" == 1 ]]; then
  build=build-offline
  cargo metadata --locked --offline --format-version 1 >/dev/null ||
    fail "offline Cargo sources missing: configure vendor or a populated CARGO_HOME"
fi
setup=()
if [[ -f "$build/meson-private/coredata.dat" ]]; then setup+=(--reconfigure); fi
CC=clang meson setup "${setup[@]}" "$build" --prefix "$OUT_DIR" --buildtype release "${scx_options[@]}"
if (( lavd_only )); then
  meson compile -C "$build" scx_lavd
  LAVD="$WORK_DIR/$build/release/scx_lavd"
  [[ -x "$LAVD" ]] || fail "scx_lavd build output missing: $LAVD"
  "$LAVD" --help >/dev/null
  install -m 0755 "$LAVD" "$OUT_DIR/bin/scx_lavd"
  (cd "$OUT_DIR/bin" && sha256sum scx_lavd > SHA256SUMS.lavd)
  cat > "$OUT_DIR/manifest-lavd.txt" <<EOF
scx_tag=$TAG
scx_source_commit=$SOURCE_SHA
scx_offline=${SCX_OFFLINE:-0}
kernel_release=$KERNEL
architecture=$(uname -m)
build_host=$(hostname)
built_at=$(date -Is)
EOF
  cat "$OUT_DIR/bin/SHA256SUMS.lavd"
  echo "LAVD package: $OUT_DIR"
  exit 0
fi
meson compile -C "$build" scx_simple scx_rusty

SIMPLE="$WORK_DIR/$build/scheds/c/scx_simple"
RUSTY="$WORK_DIR/$build/release/scx_rusty"
[[ -x "$SIMPLE" ]] || fail "scx_simple build output missing: $SIMPLE"
[[ -x "$RUSTY" ]] || fail "scx_rusty build output missing: $RUSTY"

install -m 0755 "$SIMPLE" "$OUT_DIR/bin/scx_simple"
install -m 0755 "$RUSTY" "$OUT_DIR/bin/scx_rusty"

"$OUT_DIR/bin/scx_simple" -h >/dev/null 2>&1
"$OUT_DIR/bin/scx_rusty" --help >/dev/null 2>&1

(
  cd "$OUT_DIR/bin"
  sha256sum scx_simple scx_rusty > SHA256SUMS
)

cat > "$OUT_DIR/manifest.txt" <<EOF
scx_tag=$TAG
scx_offline=${SCX_OFFLINE:-0}
scx_source_commit=$SOURCE_SHA
kernel_release=$KERNEL
btf_vmlinux=present
build_host=$(hostname)
built_at=$(date -Is)
EOF

echo "SCX v1.0.10 build complete"
echo "source: $WORK_DIR ($SOURCE_SHA)"
echo "output: $OUT_DIR/bin"
cat "$OUT_DIR/bin/SHA256SUMS"
echo "manifest: $OUT_DIR/manifest.txt"
echo "Do not commit these binaries; attach the manifest and hashes to Issue #17 / #19."
