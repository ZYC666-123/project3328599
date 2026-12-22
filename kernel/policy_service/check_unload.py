# SPDX-License-Identifier: Apache-2.0
"""L2 unload diagnostics. Never induce a watchdog or signal an external scheduler."""
import argparse
import json
from pathlib import Path
import subprocess

SYS = Path("/sys/kernel/sched_ext")


def assert_detached(status, fallback):
    if (status.get("state") != "disabled" or status.get("ops") is not None
            or status.get("fallback") is not fallback):
        raise RuntimeError("unexpected detached state")


def verify(case, backend, snapshot):
    before = snapshot()
    if case == "external":
        if before[0] != "enabled" or not before[1]:
            raise RuntimeError("need an existing external scheduler")
        # Fresh local instance has no owned child. No call to the running service.
        reply = backend.unload()
        if reply.get("error", {}).get("code") != "E_BUSY" or snapshot() != before:
            raise RuntimeError("external protection failed")
    else:
        if before != ("disabled", ""):
            raise RuntimeError("expected disabled with no ops")
        assert_detached(backend.status(), True)
        reply = backend.unload()
        if reply.get("ok") is not True or snapshot() != before:
            raise RuntimeError("fallback unload failed")
        assert_detached(backend.status(), True)
    return reply


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case", choices=["external", "fallback"])
    parser.add_argument("--socket", default="/run/ace/policy.sock")
    args = parser.parse_args()

    def snapshot():
        state = (SYS/"state").read_text().strip()
        try:
            ops = (SYS/"root/ops").read_text().strip()
        except FileNotFoundError:
            ops = ""
        print(json.dumps({"kernel": state, "ops": ops}), flush=True)
        return state, ops

    class Client:
        def call(self, endpoint, body=None):
            cmd = ["curl", "-q", "-fsS", "--max-time", "5", "--unix-socket", args.socket]
            if body is not None:
                cmd.extend(["-H", "Content-Type: application/json", "-d", body])
            response = json.loads(subprocess.check_output(cmd + ["http://localhost/" + endpoint]))
            print(json.dumps({endpoint: response}), flush=True)
            return response

        def status(self):
            return self.call("status")

        def unload(self):
            return self.call("unload", "{}")

    if args.case == "external":
        from scx_backend import ScxBackend
        backend = ScxBackend(start_monitor=False)
    else:
        backend = Client()
    result = verify(args.case, backend, snapshot)
    print(json.dumps({"case": args.case, "formal": False, "reply": result}))


if __name__ == "__main__":
    main()
