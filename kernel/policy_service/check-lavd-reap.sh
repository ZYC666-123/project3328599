#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Require one already running, exclusive test service. Never kill other owners.
set -euo pipefail
pid=${1:?policy service PID}
sock=${2:?dedicated policy socket}
out=${3:?new output directory}
[[ $pid =~ ^[1-9][0-9]*$ && -S $sock ]]
log=${4:-${ACE_POLICY_LOG:-/var/log/ace/policy_service.log}}
[[ -f $log && -r $log ]] || { echo "missing service log: $log" >&2; exit 1; }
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
# A short-lived HTTP thread can disappear between readdir and open.
# Repeat only an incomplete procfs read, never a trial or a child finding.
def read_children(tasks):
    for _ in range(3):
        threads = list(tasks.iterdir())
        if tasks / pid not in threads:
            raise SystemExit("service leader missing")
        children = {}
        incomplete = False
        for task in threads:
            try:
                ids = (task / "children").read_text().split()
            except (FileNotFoundError, ProcessLookupError):
                if task.name == pid or task.exists():
                    raise
                incomplete = True
                continue
            for child in ids:
                try:
                    children[child] = pathlib.Path("/proc", child, "stat").read_text()
                except (FileNotFoundError, ProcessLookupError):
                    children[child] = "observed child vanished before stat"
        if children or not incomplete:
            return children
    raise SystemExit("unstable task list")
children = read_children(pathlib.Path("/proc", pid, "task"))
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
    offset=$(python3 -c 'import os,sys; print(os.stat(sys.argv[1]).st_size)' "$log")
    rc=0
    python3 kernel/scx_ace/fixed_trial.py --socket "$sock" --trial scx_lavd --output "$out/$n" -- sleep 3 || rc=$?
    verify "after-$n"
    ((rc == 0)) || exit "$rc"
    python3 kernel/policy_service/verify_lavd_stop.py "$log" "$offset" "$pid" "$out/$n/stop.json"
done
echo "PASS 6/6 graceful exit, same service, disabled, empty ops, no children"
