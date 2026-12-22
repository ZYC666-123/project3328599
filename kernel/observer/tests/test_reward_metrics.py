# SPDX-License-Identifier: Apache-2.0
import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import workload_metrics as wm
import redis_probe as probe


def samples(op="GET", n=100):
    return ([dict(type="start", operation=op, start_ns=0, series_id="fixture", run_id="trial")]
            + [dict(type="request", completed_ns=i*5000000, latency_us=i, seq=i, ok=True)
               for i in range(1, n+1)]
            + [dict(type="close", completed=n, dropped=0, ts=500)])


def build(seconds=10):
    return dict(workload="throughput", mode="real", measured=True,
                finished_at="2026-12-22T11:00:00+0800", cpuset="0-3", profile="test",
                metrics=dict(duration_s=seconds, jobs=4, cpuset_cores=4),
                duration_s=60, elapsed_wall_s=90)


def parse(rows):
    result, = wm.verified_windows([(500, 500)], rows)
    return result


class RewardTests(unittest.TestCase):
    def test_exact(self):
        for op in ("GET", "SET"):
            row = parse(samples(op))
            self.assertTrue(row["decision_eligible"])
            self.assertEqual((row["throughput_req_s"], row["latency_p50_us"],
                              row["latency_p99_us"]), (200, 50, 99))
            self.assertAlmostEqual(wm.gain(row, dict(row, latency_p99_us=90),
                                           "latency_p99_us"), 9/99)

    def test_partial_errors_small_empty(self):
        rows = samples()
        rows[0]["start_ns"] = 1
        self.assertIn("partial_start", parse(rows)["reasons"])
        rows[1]["ok"] = False
        self.assertIn("request_errors", parse(rows)["reasons"])
        self.assertFalse(parse(samples(n=99))["decision_eligible"])
        self.assertIsNone(parse(samples(n=0))["latency_p99_us"])

    def test_corruption(self):
        for index, patch_ in [(0, dict(series_id="")), (1, dict(operation="SET")),
                              (2, dict(seq=3)), (2, dict(completed_ns=1)),
                              (1, dict(latency_us=float("nan"))), (-1, dict(ts=501)),
                              (-1, dict(completed=99)), (-1, dict(dropped=1))]:
            rows = samples()
            rows[index].update(patch_)
            with self.assertRaises(ValueError):
                parse(rows)
        for rows in (samples()[:-1], samples()+samples()):
            with self.assertRaises(ValueError):
                parse(rows)

    def test_late_after_close(self):
        rows = samples()
        rows.append(dict(rows[-2], seq=101))
        with self.assertRaises(ValueError):
            list(wm.verified_windows([(500, 500), (1000, 500)], rows))

    def test_legacy(self):
        rows = list(wm.redis_windows([(250, 250)], [
            dict(received_ns=0, text="GET: rps=1 x\r"),
            dict(received_ns=250000000, text="GET: rps=2 x\rGET: 2 requests per second, p50=1 msec\n")]))
        self.assertEqual(len(rows), 2)
        self.assertFalse(any(x["decision_eligible"] for x in rows))
        row = parse(samples())
        for change in (dict(estimated=True), dict(series_id="other"), dict(operation="SET"),
                       dict(decision_eligible=False), dict(source="redis_progress")):
            with self.assertRaises(ValueError):
                wm.gain(row, dict(row, **change), "throughput_req_s")

    def test_build(self):
        base = wm.build_result(build(), "src")
        self.assertEqual(base["builds_per_s"], 0.1)
        self.assertNotIn("throughput_req_s", base)
        self.assertAlmostEqual(wm.gain(base, wm.build_result(build(8), "src"), "builds_per_s"), .25)
        for change in (dict(jobs=2), dict(build_id="other"), dict(cpuset="2-5")):
            with self.assertRaises(ValueError):
                wm.gain(base, dict(base, **change), "builds_per_s")
        for data in (build(0), build(-1), dict(build(), measured=False), dict(build(), mode="skeleton")):
            with self.assertRaises(ValueError):
                wm.build_result(data, "src")

    @patch("redis_probe.time.time_ns", return_value=1)
    def test_capture_and_replay(self, _clock):
        raw = io.StringIO()
        obs = io.StringIO('{"ts":128,"window_ms":128}\n{"ts":256,"window_ms":128}\n')
        ticks = iter(range(1, 257))
        selected = probe.capture(obs, lambda: (next(ticks)*1000000, 20),
                                 "SET", "run", 2, raw, "demo")
        raw.seek(0)
        a, b = wm.verified_windows(wm.bounds(selected), map(json.loads, raw))
        self.assertFalse(a["decision_eligible"])
        self.assertTrue(b["decision_eligible"])
        self.assertEqual((a["requests"], b["requests"]), (128, 128))
