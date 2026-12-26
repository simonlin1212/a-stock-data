"""Check the published dividend_history example against offline Eastmoney rows."""
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_v39_sources import _block_defining, _defs_only  # noqa: E402


class DividendHistoryTests(unittest.TestCase):
    def history(self, *rows):
        source = Mock(return_value=list(rows))
        ns = {"eastmoney_datacenter": source}
        exec(_defs_only(_block_defining("dividend_history")), ns)
        return ns["dividend_history"]("002594")

    def test_cash_is_per_share_but_share_distributions_are_per_ten(self):
        # 002594, 2025-07-29: 10送8股转12股派39.74元(含税)
        row, = self.history({"EX_DIVIDEND_DATE": "2025-07-29 00:00:00", "PRETAX_BONUS_RMB": 39.74,
                             "IT_RATIO": 12, "BONUS_RATIO": 8, "ASSIGN_PROGRESS": "实施分配"})
        self.assertAlmostEqual(row["bonus_rmb"], 3.974)
        self.assertEqual((row["transfer_ratio"], row["bonus_ratio"]), (12, 8))
        self.assertEqual((row["date"], row["plan"]), ("2025-07-29", "实施分配"))

    def test_transfer_without_cash(self):
        row, = self.history({"IT_RATIO": 5, "PRETAX_BONUS_RMB": None})
        self.assertEqual(row["transfer_ratio"], 5)
        self.assertIsNone(row["bonus_rmb"])

    def test_cash_only_preserves_precision_and_defaults(self):
        row, empty = self.history({"PRETAX_BONUS_RMB": 30.977722, "IT_RATIO": None}, {})
        self.assertAlmostEqual(row["bonus_rmb"], 3.0977722)
        self.assertEqual(row["transfer_ratio"], 0)
        self.assertEqual(empty["bonus_rmb"], 0)
