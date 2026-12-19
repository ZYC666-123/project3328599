# SPDX-License-Identifier: Apache-2.0
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import placement_report as report


def sample(ops, ticks, migrations, start=10):
    return dict(kind="sample", state="enabled", ops=ops, missing=[],
                scaling_khz={"3": "2200000"}, threads=[dict(
                    pid=1, tid=2, comm="redis", start_ticks=start, last_cpu=3,
                    allowed="0-3", cpu_ticks=ticks, migrations=migrations)])


class PlacementReportTest(unittest.TestCase):
    def test_boundaries(self):
        records = [dict(kind="host"), sample("simple", 1, 3), sample("simple", 4, 5),
                   sample("rusty", 8, None), sample("rusty", 8, None),
                   sample("rusty", 30, 55, 11), dict(kind="end", never_sampled=[])]
        simple, rusty, reused = report.summarize(map(json.dumps, records))["threads"]
        self.assertEqual(simple["migrations"], 2)
        self.assertEqual(simple["ticks"], 3)
        self.assertEqual(simple["active_last_cpu"], {"3": 1})
        self.assertEqual(simple["khz_min"], 2200000)
        self.assertIsNone(rusty["migrations"])
        self.assertIsNone(rusty["khz_max"])
        self.assertEqual(reused["intervals"], 0)
        with self.assertRaises(ValueError):
            report.summarize(map(json.dumps, records[:-1]))

    def test_weight(self):
        with patch.object(report, "read", side_effect=["0::/test", "100", "0-3"]):
            self.assertEqual(report.weight(1)["cpu.weight"], "100")
        with patch.object(report, "read", return_value="0::/../test"):
            self.assertIsNone(report.weight(1))

    @unittest.skipUnless(sys.platform == "linux", "Linux procfs")
    def test_preflight(self):
        subprocess.run([sys.executable, str(ROOT / "placement_report.py"), "--check"],
                       check=True, timeout=15)
