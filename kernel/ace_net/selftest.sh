#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
set -euo pipefail
[[ "$(readlink /proc/self/ns/net)" != "$(readlink /proc/1/ns/net)" ]]
ip link add ace-tx type veth peer name ace-rx
trap 'ip link del ace-tx' EXIT
ip addr add 192.0.2.1/24 dev ace-tx
ip link set ace-tx up
ip link set ace-rx address 02:00:00:00:00:02
ip link set ace-rx up
ip neigh add 192.0.2.2 lladdr 02:00:00:00:00:02 nud permanent dev ace-tx
bash ace-net.sh attach ace-tx | python3 -c '
import json, sys
if json.load(sys.stdin) != {"latency": 0, "bulk": 0}: sys.exit("stale counter")'
tc -s filter show dev ace-tx egress
# Direct-action BPF has no tc action stats on some kernels. The peer's
# test-only fw classifier independently verifies the mark and packet count.
tc qdisc add dev ace-rx clsact
tc filter add dev ace-rx ingress protocol ip pref 1 handle 0x40000000/0x40000000 fw action pass
check_marked() {
    tc -s filter show dev ace-rx ingress | python3 -c '
import re, sys
stats = sys.stdin.read()
print(stats)
match = re.search(r"Sent\s+\d+ bytes\s+(\d+) pkt", stats)
if not match or int(match[1]) != int(sys.argv[1]):
    raise SystemExit("unexpected marked packet count")' "$1"
}
check_marked 0
python3 - <<'PY'
import socket
with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
    for dscp in range(64):
        for ecn in range(4):
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_TOS, dscp * 4 + ecn)
            sock.sendto(b"ace", ("192.0.2.2", 9999))
PY
tc -s filter show dev ace-tx egress
bash ace-net.sh --show ace-tx | python3 -c '
import json, sys
counts=json.load(sys.stdin)
print(counts)
if counts != {"latency":52, "bulk":4}: sys.exit("unexpected DSCP counts")'
check_marked 4
tc qdisc del dev ace-rx clsact
bash ace-net.sh detach ace-tx
for dev in ace-tx ace-rx; do
    if tc qdisc show dev "$dev" | grep -q clsact; then exit 1; fi
done
echo 'PASS DSCP 52/4 and clean detach'
