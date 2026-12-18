# SPDX-License-Identifier: Apache-2.0
# Sourced by both Meson entry points before they change directory.
scx_options=()
case "${SCX_OFFLINE:-0}" in
  0) ;;
  1)
    : "${SCX_LIBBPF_A:?set SCX_LIBBPF_A to the local libbpf.a}"
    : "${SCX_LIBBPF_H:?set SCX_LIBBPF_H to the include directory containing bpf/libbpf.h}"
    : "${SCX_BPFTOOL:?set SCX_BPFTOOL to the local bpftool executable}"
    for file in "$SCX_LIBBPF_A" "$SCX_LIBBPF_H/bpf/libbpf.h" "$SCX_BPFTOOL"; do
      [[ "$file" = /* && -f "$file" && -r "$file" ]] || {
        echo "Offline dependency missing or not absolute: $file" >&2
        exit 2
      }
    done
    [[ -x "$SCX_BPFTOOL" ]] || { echo "Not executable: $SCX_BPFTOOL" >&2; exit 2; }
    export CARGO_NET_OFFLINE=true
    scx_options=(-Doffline=true --wrap-mode=nodownload
      "-Dlibbpf_a=$SCX_LIBBPF_A" "-Dlibbpf_h=$SCX_LIBBPF_H" "-Dbpftool=$SCX_BPFTOOL")
    ;;
  *) echo "SCX_OFFLINE must be 0 or 1" >&2; exit 2 ;;
esac
