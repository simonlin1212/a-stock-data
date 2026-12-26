"""Offline regressions for the chip cost intervals in §4.6 of SKILL.md."""

import sys
import unittest
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_v39_sources import _block_defining, _defs_only  # noqa: E402


class ChipDistributionTests(unittest.TestCase):
    def setUp(self):
        ns = {}
        # The example after the definitions imports baostock and requests live data.
        exec(_defs_only(_block_defining("chip_distribution").split("# 用法", 1)[0]), ns)
        self.distribution = ns["chip_distribution"]

    def test_single_price_has_zero_cost_spread(self):
        bars = pd.DataFrame([dict(date="2026-11-02", high=10, low=10, close=10, turn=1)])
        result = self.distribution(bars)
        for level in ("70", "90"):
            self.assertEqual(result["cost_" + level], (result["peak_price"],) * 2)
            self.assertEqual(result["concentration_" + level], 0)

    def two_prices(self, turn):
        bars = pd.DataFrame([
            dict(date="2026-11-02", high=10, low=10, close=10, turn=1),
            dict(date="2026-11-03", high=11, low=11, close=11, turn=turn),
        ])
        # With 2% padding, 53 points give a 0.02 step and include both prices.
        return self.distribution(bars, grid_size=53)

    def test_cost_intervals_cover_the_price_mass(self):
        result = self.two_prices(10)
        self.assertEqual(result["cost_70"], (10, 10))
        self.assertEqual(result["cost_90"], (10, 11))
        self.assertAlmostEqual(result["avg_cost"], 10.1)

    def test_exact_quantile_stops_at_first_price_reaching_it(self):
        result = self.two_prices(5)
        self.assertEqual(result["cost_90"], (10, 10))

    def test_exact_quantile_survives_float_rounding(self):
        # 累计到 11 元正好 95%，浮点累加得 0.9499999999999998；上沿应停在 11 元，不跳到 11.5 元。
        bars = pd.DataFrame([
            dict(date="2026-11-02", high=10, low=10, close=10, turn=1),
            dict(date="2026-11-03", high=11, low=11, close=11, turn=14),
            dict(date="2026-11-04", high=10.5, low=10.5, close=10.5, turn=20),
            dict(date="2026-11-05", high=11.5, low=11.5, close=11.5, turn=5),
        ])
        result = self.distribution(bars)
        self.assertAlmostEqual(result["cost_90"][1], 11, delta=0.01)
