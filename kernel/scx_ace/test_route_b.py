import csv
import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, Mock

spec = importlib.util.spec_from_file_location('route_b', Path(__file__).with_name('route_b.py'))
r = importlib.util.module_from_spec(spec)
spec.loader.exec_module(r)
RAW = """  0.500  0.500000  50  2.00
  1.000  0.980000  98  50.00
  2.000  1.000000  100  inf
  100 requests in 1s
"""


class TestScan(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        r.OUT = Path(tmp.name)

    def test_parser(self):
        self.assertEqual(r.metrics(RAW)['p99_us'], 1500)
        for bad in ('', RAW.replace('inf', ''), RAW+'Socket errors: connect 1',
                    RAW+'Non-2xx or 3xx responses: 2'):
            with self.assertRaises(RuntimeError):
                r.metrics(bad)

    def test_scan(self):
        def measure(i, server, proc):
            return dict(p50_us=500, p99_us=900 if proc else 1000)
        with patch.object(r, 'verify'), patch.object(r, 'wait_for'), \
                patch.object(r, 'measure', side_effect=measure), patch.object(r.sp, 'Popen') as start:
            p = start.return_value
            p.pid, p.poll.return_value, p.wait.return_value = 123, None, 0
            rows = r.scan(None)
            self.assertEqual(p.terminate.call_count, 30)
            self.assertEqual(p.wait.call_count, 30)
            self.assertEqual([c.args[0][1:] for c in start.call_args_list],
                [['--slice-us', str(u), '--preempt-us', '0', '--affinity', 'none']
                 for u in (1000, 2000, 4000, 8000, 16000) for _ in range(6)])
        self.assertEqual(''.join(x['arm'] for x in rows), 'ABBA'*15)
        with self.assertRaises(RuntimeError):
            r.report(rows[:-1])
        r.report(rows)
        for name, count in [('samples', 60), ('pairs', 30), ('summary', 5)]:
            with (r.OUT/(name+'.csv')).open() as f:
                data = list(csv.DictReader(f))
            self.assertEqual(len(data), count)
        self.assertTrue(all(int(s['p99_wins']) == 6 and abs(float(s['p99_median_pct'])+10)<1e-6 for s in data))

    def test_stop(self):
        with patch.object(r.sp, 'Popen') as start:
            p = start.return_value
            p.pid, p.poll.return_value, p.wait.return_value = 123, None, 0
            with self.assertRaises(KeyboardInterrupt):
                with r.owned(['test'], 'interrupt'):
                    raise KeyboardInterrupt
            p.terminate.assert_called_once()
            p.wait.assert_called_once()
            p.wait.side_effect = [r.sp.TimeoutExpired('test', 5), -9]
            with self.assertRaises(RuntimeError):
                with r.owned(['test'], 'force'):
                    pass
            p.kill.assert_called_once()

    def test_lost(self):
        with patch.object(r, 'state', return_value=('disabled', '')):
            with self.assertRaises(RuntimeError):
                r.verify(Mock())
        with patch.object(r, 'state', return_value=('enabled', 'rusty')):
            with self.assertRaises(RuntimeError):
                r.verify()


if __name__ == '__main__':
    unittest.main()
