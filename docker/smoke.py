# SPDX-License-Identifier: Apache-2.0
"""Check the packaged L1 loop without host mounts, networking or SCX."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile

import yaml


def cli(*args):
    subprocess.run([sys.executable, "-m", "agent.cli", *args], check=True)


def main():
    if sys.version_info < (3, 11) or int(yaml.__version__.split(".")[0]) < 6:
        raise SystemExit("Require Python >=3.11 and PyYAML >=6")
    print("Python", sys.version.split()[0], "PyYAML", yaml.__version__, flush=True)
    profile = Path("config/profiles/l1.yaml")
    config = yaml.safe_load(profile.read_text(encoding="utf-8"))
    if (config["backend"]["kind"] != "mock" or
            config["observer"]["kind"] != "simulated" or
            config["resource_control"]["enabled"] is not False):
        raise SystemExit("Expected isolated mock + simulated L1 profile")
    cli("tools", "list")
    with tempfile.TemporaryDirectory(prefix="ace-l1-") as directory:
        log = Path(directory) / "decisions.jsonl"
        summary = Path(directory) / "summary.json"
        cli("run", "--profile", str(profile), "--steps", "30", "--interval", "0.1",
            "--log", str(log), "--summary-json", str(summary), "--quiet")
        cli("validate", "decisions", str(log))
        data = json.loads(summary.read_text(encoding="utf-8"))
        count = len(log.read_text(encoding="utf-8").splitlines())
        if not (data["backend"] == "mock" and data["observer"] == "simulated"
                and data["windows"] == 30 and data["applied"] >= 1
                and data["failed"] == 0 and data["degraded"] is False
                and data["data_quality"]["reportable"] is True
                and data["decisions"] == count > 0):
            raise SystemExit(f"Unexpected L1 summary: {data}")
    print("ACE L1 mock PASS")


if __name__ == "__main__":
    main()
