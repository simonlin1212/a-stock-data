"""Offline regressions for the point-in-time industry lookup in §6.7 of SKILL.md."""

import sys
import unittest
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_v39_sources import _block_defining, _defs_only  # noqa: E402


class IndustryAsOfTests(unittest.TestCase):
    def setUp(self):
        ns = {}
        exec(_defs_only(_block_defining("sw_industry_as_of")), ns)
        self.lookup = ns["sw_industry_as_of"]
        self.history = pd.DataFrame({
            "code": ["000001", "000001", "000001", "000002"],
            "start_date": pd.to_datetime(["2021-07-30", "2014-02-21", "1991-04-03", "2015-01-01"]),
            "industry_code": ["480301", "480101", "440101", "110101"],
            "l1_code": ["480000", "480000", "440000", "110000"],
            "l2_code": ["480300", "480100", "440100", "110100"],
        }, index=[0, 1, 1, 0])

    def test_newest_first_history_uses_latest_eligible_change(self):
        result = self.lookup(self.history, "000001", "2016-01-01")
        self.assertEqual(result["industry_code"], "480101")
        self.assertEqual(result["since"], "2014-02-21")

    def test_change_is_effective_on_its_start_date(self):
        result = self.lookup(self.history, "000001", "2021-07-30")
        self.assertEqual(result["industry_code"], "480301")

    def test_no_change_before_first_record(self):
        self.assertIsNone(self.lookup(self.history, "000001", "1990-01-01"))

    def test_same_day_keeps_last_record(self):
        revised = self.history.iloc[[1]].assign(industry_code="480102")
        combined = pd.concat([self.history, revised])
        result = self.lookup(combined, "000001", "2016-01-01")
        self.assertEqual(result["industry_code"], "480102")
