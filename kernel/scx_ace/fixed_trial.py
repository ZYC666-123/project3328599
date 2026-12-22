# SPDX-License-Identifier: Apache-2.0
"""Fixed-policy diagnostic plan and one-shot trial, never used by the live router."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "policy_service"))
from scx_backend import ace_schema

SYSFS = Path("/sys/kernel/sched_ext")


def candidates():
    plan = {"default": None}
    for name in ("scx_simple", "scx_rusty", "scx_lavd"):
        plan[name] = {"policy": name, "params": {}}
    for name, params in ace_schema()["x-ace-presets"].items():
        plan[name] = {"policy": "scx_ace", "params": params}
    return plan


def check_state(expected, status, root):
    state = "enabled" if expected else "disabled"
    if (status.get("state") != state or status.get("ops") != expected
            or status.get("fallback") is not False):
        raise RuntimeError(f"unexpected service state: {status}")
    if (root / "state").read_text().strip() != state:
        raise RuntimeError("kernel state mismatch")
    try:
        ops = (root / "root/ops").read_text().strip()
    except FileNotFoundError:
        ops = ""
    if ops.removeprefix("scx_") != (expected or "").removeprefix("scx_"):
        raise RuntimeError(f"kernel ops mismatch: {ops}")


def trial(request, api, workload, root=SYSFS):
    check_state(None, api("status"), root)
    if request is None:
        workload()
        check_state(None, api("status"), root)
        return
    policy = request["policy"]
    if policy not in {p["name"] for p in api("policies")}:
        raise RuntimeError(f"not available: {policy}")
    # Only in an exclusive service window. Never detach a rejected or foreign request.
    accepted = False
    uncertain = True
    try:
        reply = api("apply", request)
        uncertain = False
        if reply.get("ok") is not True:
            raise RuntimeError(f"apply failed: {reply}")
        accepted = True
        check_state(policy, api("status"), root)
        workload()
        check_state(policy, api("status"), root)
    finally:
        if uncertain:
            print("Apply response lost. Check service and kernel state manually.", file=sys.stderr)
        if accepted:
            if api("unload", {}).get("ok") is not True:
                raise RuntimeError("unload failed; inspect kernel state")
            check_state(None, api("status"), root)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trial", choices=candidates())
    parser.add_argument("--socket", default="/run/ace/policy.sock")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--timeout", type=int, default=120)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if not args.trial:
        if args.command:
            parser.error("workload requires --trial")
        print(json.dumps(candidates(), indent=2))
        return
    if not args.output or args.command[:1] != ["--"] or len(args.command) < 2 or args.timeout <= 0:
        parser.error("use --trial NAME --output NEW_DIR -- COMMAND [ARGS...]")
    out = args.output
    out.mkdir(mode=0o700)
    record = {"formal": False, "candidate": args.trial, "command": args.command[1:],
              "events": [], "success": False}

    def api(endpoint, body=None):
        cmd = ["curl", "-q", "-fsS", "--max-time", "5", "--unix-socket", args.socket]
        if body is not None:
            cmd += ["-H", "Content-Type: application/json", "-d", json.dumps(body)]
        answer = json.loads(subprocess.check_output(cmd + ["http://localhost/" + endpoint]))
        record["events"].append({"ts_ns": time.time_ns(), "endpoint": endpoint,
                                 "request": body, "response": answer})
        return answer

    def workload():
        with (out / "workload.log").open("xb") as log:
            record["start_ns"] = time.time_ns()
            try:
                result = subprocess.run(args.command[1:], timeout=args.timeout,
                                        stdout=log, stderr=subprocess.STDOUT)
                record["returncode"] = result.returncode
                result.check_returncode()
            finally:
                record["end_ns"] = time.time_ns()

    try:
        trial(candidates()[args.trial], api, workload)
        record["success"] = True
    except BaseException as exc:
        record["error"] = repr(exc)
        raise
    finally:
        (out / "trial.json").write_text(json.dumps(record, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
