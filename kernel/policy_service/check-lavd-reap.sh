#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Require one already running, exclusive test service. Never kill other owners.
set -euo pipefail
pid=${1:?policy service PID}
sock=${2:?dedicated policy socket}
out=${3:?new output directory}
[[ $pid =~ ^[1-9][0-9]*$ && -S $sock ]]
mkdir -m 700 -- "$out"
verify() {
    python3 - "$pid" "$sock" "$out/$1.json" <<'PY'
import json, pathlib, socket, struct, sys
pid, path, output = sys.argv[1:]
with socket.socket(socket.AF_UNIX) as s:
    s.connect(path)
    peer = struct.unpack("3i", s.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[0]
if peer != int(pid):
    raise SystemExit("unexpected service owner")
children = {}
for task in pathlib.Path("/proc", pid, "task").iterdir():
    for child in (task / "children").read_text().split():
        children[child] = pathlib.Path("/proc", child, "stat").read_text()
root = pathlib.Path("/sys/kernel/sched_ext")
state = (root / "state").read_text().strip()
ops = (root / "root/ops").read_text().strip() if (root / "root/ops").exists() else ""
pathlib.Path(output).write_text(json.dumps(dict(pid=peer, children=children, state=state, ops=ops)))
if children or state != "disabled" or ops:
    raise SystemExit("service still has children or scheduler is active")
PY
}
verify before
for n in 1 2 3 4 5 6; do
    rc=0
    python3 kernel/scx_ace/fixed_trial.py --socket "$sock" --trial scx_lavd --output "$out/$n" -- sleep 3 || rc=$?
    verify "after-$n"
    ((rc == 0)) || exit "$rc"
done
echo "PASS 6/6 same service, disabled, empty ops, no children"
