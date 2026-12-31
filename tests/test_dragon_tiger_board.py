"""Offline regressions for the seats and institution totals of dragon_tiger_board in §3.5 of SKILL.md."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_v39_sources import _block_defining  # noqa: E402

DAY = "2026-12-30"


def listing(trade_id, reason, day=DAY):
    return {"TRADE_ID": trade_id, "TRADE_DATE": day + " 00:00:00", "EXPLANATION": reason,
            "BILLBOARD_NET_AMT": 1e7, "TURNOVERRATE": 10}


def seat(buy, sell, trade_id="1", code="0", name="机构专用"):
    return {"TRADE_ID": trade_id, "OPERATEDEPT_CODE": code, "OPERATEDEPT_NAME": name,
            "BUY": buy * 1e4, "SELL": sell * 1e4, "NET": (buy - sell) * 1e4}


class DragonTigerBoardTests(unittest.TestCase):
    def board(self, listings, buys=(), sells=()):
        tables = {"RPT_DAILYBILLBOARD_DETAILSNEW": listings, "RPT_BILLBOARD_DAILYDETAILSBUY": buys,
                  "RPT_BILLBOARD_DAILYDETAILSSELL": sells}
        self.calls = []

        def query(report, page_size, **kwargs):
            self.calls.append(report)
            return list(tables[report])[:page_size]

        ns = {"eastmoney_datacenter": query}
        exec(_block_defining("dragon_tiger_board").split("# 用法")[0], ns)
        return ns["dragon_tiger_board"]("002212", DAY)

    def test_institution_counts_both_amounts_of_every_seat(self):
        # 002212 2026-12-30 的真实机构席位（万元）；只算单边会得到 11282
        result = self.board([listing("1", "日换手率达到20%的前5只证券")],
                            [seat(17442, 1643), seat(5435, 3903), seat(900, 0, code="10131609", name="某营业部")],
                            [seat(952, 11595)])
        self.assertEqual(result["institution"], {"buy_amt": 23829, "sell_amt": 17141, "net_amt": 6688})
        self.assertEqual(len(result["seats"]["buy"]), 3)
        self.assertEqual(result["seats"]["sell"][0], {"name": "机构专用", "buy_amt": 952, "sell_amt": 11595, "net": -10643})

    def test_seat_on_both_lists_counts_once_but_equal_seats_on_one_list_do_not_merge(self):
        both = self.board([listing("1", "原因")], [seat(300, 200)], [seat(300, 200)])
        self.assertEqual(both["institution"], {"buy_amt": 300, "sell_amt": 200, "net_amt": 100})
        twins = self.board([listing("1", "原因")], [seat(300, 0), seat(300, 0)])
        self.assertEqual(twins["institution"]["buy_amt"], 600)

    def test_reasons_on_one_day_are_kept_apart_and_single_day_wins(self):
        listings = [listing(2, "连续三个交易日内，涨幅偏离值累计达到30%的证券"), listing(1, "日涨幅达到15%的前5只证券"),
                    listing(3, "日换手率达到30%的前5只证券")]
        buys = [seat(n * 100 + i, 0, str(n)) for n in (2, 1, 3) for i in range(5)]
        sells = [seat(0, n * 10 + i, str(n)) for n in (2, 1, 3) for i in range(5)]
        result = self.board(listings, buys, sells)
        self.assertEqual([b["reason"] for b in result["boards"]], [x["EXPLANATION"] for x in listings])
        self.assertEqual([b["institution"]["net_amt"] for b in result["boards"]], [900, 450, 1350])
        self.assertEqual(result["institution"], result["boards"][1]["institution"])
        self.assertEqual(result["seats"], result["boards"][1]["seats"])
        self.assertEqual([len(b["seats"][side]) for b in result["boards"] for side in ("buy", "sell")], [5] * 6)

    def test_multi_day_board_is_used_when_it_is_the_only_one(self):
        result = self.board([listing("1", "连续三个交易日内，跌幅偏离值累计达到20%的证券")], [seat(50, 0)])
        self.assertEqual(result["institution"]["net_amt"], 50)

    def test_only_the_latest_day_has_boards(self):
        result = self.board([listing("2", "最近"), listing("1", "较早", "2026-12-28")], [seat(100, 0, "2")])
        self.assertEqual([b["reason"] for b in result["boards"]], ["最近"])
        self.assertEqual(len(result["records"]), 2)

    def test_not_listed_skips_seat_queries(self):
        result = self.board([])
        self.assertEqual(result, {"records": [], "seats": {"buy": [], "sell": []}, "boards": [],
                                  "institution": {"buy_amt": 0, "sell_amt": 0, "net_amt": 0}})
        self.assertEqual(self.calls, ["RPT_DAILYBILLBOARD_DETAILSNEW"])


if __name__ == "__main__":
    unittest.main()
