#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
set -euo pipefail
cd -- "$(dirname -- "$0")"
action=${1:-}
dev=${2:-}
pref=49152
compile() {
    local -a includes=()
    if command -v gcc >/dev/null; then
        includes+=("-I/usr/include/$(gcc -dumpmachine)")
    fi
    clang -O2 -g -target bpf -Wall -Werror "${includes[@]}" -c ace_net.bpf.c -o ace_net.bpf.o
}
# Read the map belonging to this interface and filter, never a global name.
program() {
    tc -j filter show dev "$dev" egress pref "$pref" | python3 -c '
import json,sys
rows=json.load(sys.stdin)
ids=[o["id"] for r in rows if r.get("kind")=="bpf"
     for o in [r.get("options") or {}, r] if "id" in o]
ids=list(set(ids))
if len(ids)!=1: raise SystemExit(f"expected exactly one ACE program: {rows}")
print(ids[0])'
}
show() {
    local id
    id=$(program)
    python3 counters.py "$id"
}
case "$action" in
    build) compile; exit ;;
    selftest) exec unshare --net bash selftest.sh ;;
esac
# Limit manual operations to a dedicated test veth in a private namespace.
[[ "$dev" == ace-tx && "$(readlink /proc/self/ns/net)" != "$(readlink /proc/1/ns/net)" ]] ||
    { echo "use selftest or an isolated ace-tx test interface" >&2; exit 2; }
case "$action" in
    attach)
        compile
        tc qdisc add dev "$dev" clsact
        if ! tc filter add dev "$dev" egress protocol ip pref "$pref" handle 1 bpf da obj ace_net.bpf.o sec tc; then
            tc qdisc del dev "$dev" clsact
            exit 1
        fi
        show ;;
    --show) show ;;
    detach)
        show
        tc filter del dev "$dev" egress protocol ip pref "$pref" handle 1 bpf
        if tc -j filter show dev "$dev" ingress | python3 -c 'import json,sys; sys.exit(bool(json.load(sys.stdin)))' &&
           tc -j filter show dev "$dev" egress | python3 -c 'import json,sys; sys.exit(bool(json.load(sys.stdin)))'; then
            tc qdisc del dev "$dev" clsact
        fi ;;
    *) exit 2 ;;
esac
