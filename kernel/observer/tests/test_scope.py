# SPDX-License-Identifier: Apache-2.0
import sys
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from capture_scope import validate


class ScopeTest(unittest.TestCase):
    def test_defaults(self):
        path = "/sys/fs/cgroup/system.slice/ace-workload.scope"
        for f in ("ace-observer.service", "observer.c", "README.md"):
            content = (ROOT / f).read_text(encoding="utf8")
            self.assertIn(path, content)
            self.assertNotIn("/sys/fs/cgroup/ace.slice", content)

    def test_strict_live_sample(self):
        row = dict(cgroups=[dict(name="ace-workload.scope")], psi_cpu_available=False,
                   psi_io_available=True, psi_cpu_some=0., psi_io_some=.1,
                   cpu_util_max=.98, cpu_util_p95=.98, busy_cpu_count=1, cpuset_count=16)
        validate(row)
        validate(dict(row, cpuset_count=20, cpu_util_p95=.8))
        for k in ("psi_cpu_available", "psi_io_available", "cpu_util_max",
                  "cpu_util_p95", "busy_cpu_count", "cpuset_count"):
            with self.assertRaises((ValueError, KeyError)):
                validate({a: v for a, v in row.items() if a != k})
        for change in [dict(cgroups=[]), dict(psi_cpu_some=.2), dict(cpu_util_p95=.9),
                       dict(busy_cpu_count=17), dict(cpuset_count=True)]:
            with self.assertRaises(ValueError):
                validate(dict(row, **change))
