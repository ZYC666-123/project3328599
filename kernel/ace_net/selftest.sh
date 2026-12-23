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
bash ace-net.sh detach ace-tx
if tc qdisc show dev ace-tx | grep -q clsact; then exit 1; fi
echo 'PASS DSCP 52/4 and clean detach'
