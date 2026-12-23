# SPDX-License-Identifier: Apache-2.0
"""Read only newly appended L2 windows from a live observer, then run the Agent CLI."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import time


def validate(x):
    for name in ("cpu", "io"):
        flag = x.get(f"psi_{name}_available")
        if type(flag) is not bool or (not flag and x.get(f"psi_{name}_some") != 0.0):
            raise ValueError("invalid PSI flags or placeholder")
    if not any(c.get("name") == "ace-workload.scope" for c in x["cgroups"]):
        raise ValueError("missing workload scope")
    n, busy = x["cpuset_count"], x["busy_cpu_count"]
    peak, p95 = x["cpu_util_max"], x["cpu_util_p95"]
    if not (type(n) is int and n >= 1 and type(busy) is int and 0 <= busy <= n
            and all(type(v) in (int, float) for v in (peak, p95))
            and 0 <= p95 <= peak <= 1 and (n >= 20 or peak == p95)):
        raise ValueError("invalid CPU window")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--input", type=Path, default=Path("/var/lib/ace/observations.jsonl"))
    args = parser.parse_args()
    args.output.mkdir(mode=0o700)
    dest = args.output / "observations.jsonl"
    with args.input.open("rb") as stream, dest.open("xb") as out:
        stream.seek(0, 2)
        start = time.time_ns() // 1000000
        deadline = time.monotonic() + 25
        pending = b""
        previous = start
        count = 0
        while count < 5:
            if time.monotonic() >= deadline:
                raise TimeoutError("need five consecutive fresh windows with scope and local CPU fields")
            pending += stream.readline()
            if not pending.endswith(b"\n"):
                time.sleep(.1)
                continue
            line, pending = pending, b""
            try:
                row = json.loads(line)
                if row["ts"] - row["window_ms"] < start:
                    continue
                validate(row)
            except (ValueError, KeyError) as err:
                if count:
                    raise
                print(err, file=sys.stderr)
                continue
            if row["ts"] <= previous or (count and abs(row["ts"] - row["window_ms"] - previous) > 5):
                raise ValueError("observation clock discontinuity")
            previous = row["ts"]
            out.write(line)
            count += 1
    check = subprocess.run([sys.executable, "-m", "agent.cli", "validate", "observations",
                            str(dest), "--json"], capture_output=True)
    (args.output / "validate.log").write_bytes(check.stdout + check.stderr)
    print("windows=5 validate_rc=", check.returncode)
    check.check_returncode()


if __name__ == "__main__":
    main()
