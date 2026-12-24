# SPDX-License-Identifier: Apache-2.0
"""Validate only the bytes appended during one exclusive LAVD trial."""
import json
import sys
from pathlib import Path


def verify(events, owner):
    if any(e.get("service_pid") != owner for e in events):
        raise ValueError("unexpected service PID")
    if any(e["event"] == "kill_requested" for e in events):
        raise ValueError("SIGKILL requested")
    names = ("spawn", "registered", "stop_requested", "term_wait", "stop_result", "unload_confirmed")
    selected = [e for e in events if e["event"] in names]
    if tuple(e["event"] for e in selected) != names:
        raise ValueError("missing, duplicated or out-of-order lifecycle events")
    spawn, registered, request, wait, result, end = selected
    pid = spawn["pid"]
    if not pid or any(e["pid"] != pid or e["policy"] != "scx_lavd" for e in selected[:-1]):
        raise ValueError("wrong scheduler or child PID")
    if request["reason"] != "unload" or request["exit_before"] is not None:
        raise ValueError("unexpected stop or early exit")
    if result["exit_code"] != 0 or result["reaped"] is not True or result["detached"] is not True:
        raise ValueError("abnormal exit or incomplete cleanup")
    if end["fallback"] is not False or end["state"] != "disabled" or end["ops"]:
        raise ValueError("unload not clean")
    return dict(pid=pid, service_pid=owner, exit_code=0, elapsed_ms=result["elapsed_ms"],
                grace_s=wait["grace_s"], budget_s=request["budget_s"], graceful=True)


if __name__ == "__main__":
    log, offset, owner, output = sys.argv[1:]
    with open(log, "rb") as stream:
        stream.seek(int(offset))
        events = [json.loads(line.split(b"scx_event ", 1)[1])
                  for line in stream if b"scx_event " in line]
    try:
        summary = verify(events, int(owner))
    except (KeyError, ValueError) as exc:
        Path(output).write_text(json.dumps(dict(graceful=False, error=str(exc), events=events)))
        raise SystemExit(f"LAVD graceful exit failed: {exc}")
    Path(output).write_text(json.dumps(summary))
    print(json.dumps(summary))
