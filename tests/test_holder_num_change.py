"""Offline regression tests for the shareholder history example in section 4.3."""

import sys
import unittest
from pathlib import Path
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_v39_sources import _block_defining, _defs_only  # noqa: E402


class TestHolderNumChange(unittest.TestCase):
    def setUp(self):
        self.query = Mock()
        ns = {"eastmoney_datacenter": self.query}
        exec(_defs_only(_block_defining("holder_num_change")), ns)
        self.history = ns["holder_num_change"]

    def test_requests_history_and_maps_average_holdings(self):
        self.query.return_value = [
            {"END_DATE": "2025-07-10 00:00:00", "HOLDER_NUM": 95,
             "HOLDER_NUM_CHANGE": -5, "HOLDER_NUM_RATIO": -5.0, "AVG_HOLD_NUM": 1234.5},
            {"END_DATE": "2025-06-30 00:00:00", "HOLDER_NUM": 100, "AVG_HOLD_NUM": None},
        ]
        rows = self.history("000001", page_size=2)
        self.assertEqual(rows[0], {
            "date": "2025-07-10", "holder_num": 95, "change_num": -5,
            "change_ratio": -5.0, "avg_shares": 1234.5,
        })
        self.assertEqual(rows[1]["date"], "2025-06-30")
        self.assertIsNone(rows[1]["avg_shares"])
        self.query.assert_called_once_with(
            "RPT_HOLDERNUM_DET", filter_str='(SECURITY_CODE="000001")',
            page_size=2, sort_columns="END_DATE", sort_types="-1",
        )

    def test_no_disclosures(self):
        self.query.return_value = []
        self.assertEqual(self.history("000001"), [])
