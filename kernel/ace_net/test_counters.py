# SPDX-License-Identifier: Apache-2.0
import unittest
from unittest.mock import patch
from counters import counts


class TestCounters(unittest.TestCase):
    @patch("counters.query")
    def test_format(self, query):
        import sys
        raw = [hex(x) for x in (52).to_bytes(8, sys.byteorder)]
        query.side_effect = [dict(name="ace_egress", type="sched_cls", map_ids=[17]),
                             dict(name="ace_dscp"), dict(value=raw), dict(value=4)]
        self.assertEqual(counts("8"), {"latency": 52, "bulk": 4})
        self.assertEqual(query.call_args.args[:4], ("map", "lookup", "id", "17"))

    @patch("counters.query")
    def test_foreign(self, query):
        query.return_value = dict(name="other")
        with self.assertRaises(ValueError):
            counts("8")
