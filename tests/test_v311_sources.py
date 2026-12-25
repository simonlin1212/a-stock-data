"""Test the V3.11 additions shipped inside SKILL.md (marker blocks v311-*): 12 main entries, 7 backups.

Offline: python3 -m unittest discover -s tests -v
Live (~2 min, 24 real calls): ASTOCK_LIVE_V311=2026-12-11 python3 -m unittest tests.test_v311_sources -v
The live date must be a trading day whose exchange files are already published.
"""

import ast
import json
import os
import re
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_v39_sources import SKILL, Response, _block_defining, _marker_code, load_shipped_code  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
MARKERS = ["v311-market-snapshot", "v311-ths-kline", "v311-etf-pcf", "v311-suspension", "v311-nbs",
           "v311-chinamoney", "v311-index-daily", "v311-fund", "v311-backups"]
MAIN = ["market_snapshot", "ths_kline", "etf_pcf", "suspension_list", "nbs_data", "cny_central_parity",
        "shibor_rates", "index_daily", "fund_list", "fund_nav", "fund_holdings", "fund_rank"]
BACKUPS = ["fund_flow_tencent", "board_rank_tencent", "stock_boards_tencent", "limit_pool_cls",
           "block_trade_tdx", "dragon_tiger_tdx", "sse_daily_kline"]
BEIJING = timezone(timedelta(hours=8))


def load_v311():
    ns = load_shipped_code()
    for marker in MARKERS:
        exec(compile(_marker_code(marker), f"SKILL.md:{marker}", "exec"), ns)
    return ns


def ms(text):
    return int(datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=BEIJING).timestamp() * 1000)


class ShapeTests(unittest.TestCase):
    def test_every_new_function_is_wrapped_and_routed(self):
        ns = load_v311()
        table = SKILL.split("## 端点路由速查", 1)[1].split("\n## ", 1)[0]
        for name in MAIN + BACKUPS + ["nbs_catalog"]:
            with self.subTest(name=name):
                self.assertTrue(callable(ns.get(name)))
                self.assertRegex(_block_defining(name), rf"@_v39_contract\ndef {name}\(")
                self.assertRegex(table, rf"`{name}[(`]")

    def test_blocks_run_on_their_own_after_the_shared_helpers(self):
        """每个代码块都要自己 import 齐；只有备胎块声明了依赖 §1.8。
        这里只给共用 helper，再逐块执行，漏 import 会在取名字时报 NameError。"""
        base = load_shipped_code()
        for marker in MARKERS:
            with self.subTest(marker=marker):
                ns = dict(base)
                for name in ("json", "time", "timedelta", "timezone", "unescape", "ElementTree"):
                    ns.pop(name, None)
                code = _marker_code(marker)
                exec(compile(code, marker, "exec"), ns)
                tree = ast.parse(code, feature_version=(3, 9))
                used = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}
                bound = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name) and not isinstance(n.ctx, ast.Load)}
                bound |= {a.arg for n in ast.walk(tree) if isinstance(n, ast.arguments) for a in n.args + n.kwonlyargs}
                bound |= {n.name for n in ast.walk(tree) if isinstance(n, ast.ExceptHandler) and n.name}
                builtins = set(dir(__import__("builtins")))
                missing = used - bound - builtins - set(ns)
                allowed = {"_tencent_rank_all", "TENCENT_RANK_BASE"} if marker == "v311-backups" else set()
                self.assertEqual(missing - allowed, set())

    def test_python39_syntax(self):
        for marker in MARKERS:
            with self.subTest(marker=marker):
                self.assertIsNone(re.search(r"\w\s*\|\s*None\b", _marker_code(marker)), "PEP 604 union breaks Python 3.9")

    def test_published_counts_agree_everywhere(self):
        """层数、端点数、来源数写在十几处，改一处漏一处是这个仓库最常见的错。"""
        sources = [int(n) for n in re.findall(r"^\| ([0-9]+) \| ", SKILL.split("\n## 数据源优先级\n", 1)[1]
                                              .split("\n## ", 1)[0], re.M)]
        self.assertEqual(sources, list(range(1, 38)))
        self.assertEqual(len(re.findall(r"^## Layer [0-9]+:", SKILL, re.M)), 16)
        self.assertIn("十六层数据架构，106 个能力端点（94 主端点 + 12 备胎）、37 个来源", SKILL)
        self.assertIn("十六层·106端点(含12备胎)·37个来源", SKILL.split("---", 2)[1])
        zh, en = ((ROOT / name).read_text(encoding="utf-8") for name in ("README.md", "README_en.md"))
        for text, title, count in ((zh, "## 106 个端点能力清单", "共 94 个主入口、12 个备胎"),
                                   (en, "## 106 Endpoints", "94 primary entries and 12 backups")):
            self.assertIn(title, text)
            self.assertIn(count, text)
            table = text.split("<summary><b>", 1)[1].split("</details>", 1)[0]
            self.assertTrue(table.startswith(("37 个来源", "All 37 sources")), table[:40])
            self.assertEqual([int(n) for n in re.findall(r"^\| ([0-9]+) \| ", table, re.M)], list(range(1, 38)))
            body = text.split(title, 1)[1].split("\n## ", 1)[0]
            body = re.split(r"\n### (?:鉴权要求|Authentication)", body)[0]
            html = len(re.findall(r"^<tr><td", body, re.M))
            markdown = len([r for r in re.findall(r"^\| (.+?) \|", body, re.M) if r not in ("端点", "Endpoint")])
            self.assertEqual(html + markdown, 107)       # 106 = 107 − 2 行不计 + 1（日内异动一行两个端点）


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ns = load_v311()

    def serve(self, *responses, name="_v39_http"):
        """按调用次序吐出假响应；返回 mock 以便查请求参数。"""
        mock = MagicMock(side_effect=[r if isinstance(r, Response) else Response(payload=r) for r in responses])
        patcher = patch.dict(self.ns, {name: mock})
        patcher.start()
        self.addCleanup(patcher.stop)
        return mock


def rank_row(code, **over):
    row = {"code": code, "name": " 测试 ", "state": "", "stock_type": "GP-A", "zxj": "10.5", "zd": "0.1", "zdf": "0.96",
           "volume": "1000", "turnover": "105", "hsl": "1", "lb": "1", "zf": "2", "pe_ttm": "-5", "pn": "1.2",
           "zsz": "50", "ltsz": "40", "zljlr": "12.5", "zdf_d5": "1", "zdf_d10": "1", "zdf_d20": "1", "zdf_d60": "1",
           "zdf_w52": "1", "zdf_y": "1"}
    return dict(row, **over)


def rank_page(total, rows):
    return {"code": 0, "data": {"total": total, "rank_list": rows}}


class SnapshotTests(Base):
    def test_rescans_until_complete_when_ranks_shift(self):
        """盘中翻页：第一遍漏了一只，要整遍重来；上一遍的旧价不能拿来补缺。"""
        rows = [rank_row(f"sh60000{i}") for i in range(1, 8)]
        stale = [dict(r, zxj="9") for r in rows]
        passes = [stale[:6] + stale[5:6], rows[1:] + rows[6:], rows]        # 第一遍漏 600007，第二遍漏 600001
        mock = self.serve(*[rank_page(7, part) for order in passes for part in (order[:5], order[4:])])
        out = self.ns["market_snapshot"]()
        self.assertEqual(list(out.code), [f"sh60000{i}" for i in range(1, 8)])
        self.assertEqual(set(out.price), {10.5})
        self.assertEqual([call.kwargs["params"]["offset"] for call in mock.call_args_list], [0, 4] * 3)
        self.assertEqual((out.name[0], out.pe_ttm[0], out.main_net_wan[0]), ("测试", -5, 12.5))

    def test_pages_overlap_so_small_rank_shifts_lose_nothing(self):
        """翻到第二页时榜单整体往前挪了一名：没有重叠就会漏掉刚好跨页的那只。"""
        rows = [rank_row(f"sh6000{i:02d}") for i in range(20)]
        order, calls = list(rows), []

        def page(path, params, what):
            calls.append(params["offset"])
            got = order[params["offset"]:params["offset"] + 10]
            order.append(order.pop(0))                              # 取完一页，第一名掉到最后
            return 20, got
        with patch.dict(self.ns, {"_tencent_rank_page": page}):
            self.assertEqual(len(self.ns["_tencent_rank_all"]("x", {}, 10, "榜单")), 20)
        self.assertEqual(calls, [0, 8, 16])

    def test_shrinking_total_restarts_instead_of_passing_as_complete(self):
        """第一页说 3 只、第二页说 2 只还给空页：不能拿变小的总数当「取齐了」。"""
        a, b, c = (rank_row(f"sh60000{i}") for i in (1, 2, 3))
        old = rank_row("sh600001", zxj="9")
        self.serve(rank_page(3, [old, b]), rank_page(2, []), rank_page(3, [a, b]), rank_page(3, [b, c]))
        out = self.ns["market_snapshot"]()
        self.assertEqual((len(out), out.price[0]), (3, 10.5))            # 作废那一遍的旧价格不能混进来
        self.serve(*[rank_page(3, [a, b]), rank_page(2, [])] * 4)
        with self.assertRaisesRegex(RuntimeError, "不完整"):
            self.ns["market_snapshot"]()

    def test_incomplete_after_four_scans_is_an_error(self):
        self.serve(*[rank_page(2, [rank_row("sh600001")]), rank_page(2, [])] * 4)
        with self.assertRaisesRegex(RuntimeError, "不完整"):
            self.ns["market_snapshot"]()

    def test_beijing_flow_is_unknown_and_halt_flag(self):
        """北交所的主力净流入来源恒填 0；当成 0 会被读成「资金不进不出」。"""
        self.serve(rank_page(2, [rank_row("bj920982", zljlr="0"), rank_row("sz000001", state="S")]))
        out = self.ns["market_snapshot"]().set_index("code")
        self.assertTrue(out.main_net_wan.isna()["bj920982"])
        self.assertEqual(out.main_net_wan["sz000001"], 12.5)
        self.assertEqual(out.suspended.to_dict(), {"bj920982": False, "sz000001": True})

    def test_growth_board_is_filtered_from_the_full_list(self):
        mock = self.serve(rank_page(2, [rank_row("sz300750", stock_type="GP-A-CYB"), rank_row("sh600001")]))
        self.assertEqual(list(self.ns["market_snapshot"]("cyb").code), ["sz300750"])
        self.assertEqual(mock.call_args.kwargs["params"]["board_code"], "aStock")
        self.serve(rank_page(1, [rank_row("sh600001")]))
        with self.assertRaises(RuntimeError):
            self.ns["market_snapshot"]("cyb")

    def test_star_market_uses_the_full_list_so_units_match(self):
        """科创板自己的榜单按股、元给量额，全市场榜单按手、万元；混用会差 100 倍。"""
        mock = self.serve(rank_page(2, [rank_row("sh688981", stock_type="GP-A-KCB"), rank_row("sh600001", stock_type="GP-A")]))
        self.assertEqual(list(self.ns["market_snapshot"]("kcb").code), ["sh688981"])
        self.assertEqual(mock.call_args.kwargs["params"]["board_code"], "aStock")

    def test_bad_board_error_payload_and_missing_field(self):
        with self.assertRaises(ValueError):
            self.ns["market_snapshot"]("hk")
        self.serve({"code": 1, "msg": "x", "data": None})
        with self.assertRaises(RuntimeError):
            self.ns["market_snapshot"]()
        broken = rank_row("sh600001")
        del broken["zsz"]
        self.serve(rank_page(1, [broken]))
        with self.assertRaisesRegex(RuntimeError, "zsz"):
            self.ns["market_snapshot"]()


def ths(*bars, code="600519", market="17", fields=("1", "7", "8", "9", "11", "13", "19")):
    return {"status_code": 0, "data": {"quote_data": [{"code": code, "market": market, "data_fields": list(fields),
                                                       "value": [list(b) for b in bars]}]}}


THS_EMPTY = {"status_code": 0, "data": {"quote_data": []}}


class ThsKlineTests(Base):
    def test_market_codes(self):
        for code, expected in {"600519": ("600519", "17", "sh600519"), "688981": ("688981", "17", "sh688981"),
                               "900901": ("900901", "18", "sh900901"), "510300": ("510300", "20", "sh510300"),
                               "sh000001": ("1A0001", "16", "sh000001"), "sh000300": ("1B0300", "16", "sh000300"),
                               "000001": ("000001", "33", "sz000001"), "200012": ("200012", "34", "sz200012"),
                               "399006": ("399006", "32", "sz399006"), "159915": ("159915", "36", "sz159915"),
                               "123107": ("123107", "35", "sz123107"), "113052": ("113052", "19", "sh113052"),
                               "920982": ("920982", "151", "bj920982")}.items():
            with self.subTest(code=code):
                self.assertEqual(self.ns["_ths_symbol"](code), expected)

    def test_rows_dates_and_window_edges(self):
        mock = self.serve(ths((ms("2026-12-10 00:00"), 1, 3, 1, 2, 100, 200), (ms("2026-12-11 00:00"), 2, 4, 2, 3, 50, 150),
                              (ms("2026-12-14 00:00"), 3, 5, 3, 4, 60, 240)))
        out = self.ns["ths_kline"]("600519", start="2026-12-11", end="2026-12-11")
        self.assertEqual(out.iloc[0][["code", "adjust", "date", "open", "high", "low", "close", "volume", "amount"]].tolist(),
                         ["sh600519", "none", "2026-12-11", 2, 4, 2, 3, 50, 150])
        self.assertEqual(len(out), 1)
        body = json.loads(mock.call_args.kwargs["data"])
        self.assertEqual((body["begin_time"], body["end_time"]), (ms("2026-12-11 00:00"), ms("2026-12-12 00:00") - 1))

    def test_minute_bars_keep_the_clock(self):
        self.serve(ths((ms("2026-12-14 09:30"), 1, 1, 1, 1, 0, 0), (ms("2026-12-14 09:31"), 1, 2, 1, 2, 10, 15), code="510300", market="20"))
        out = self.ns["ths_kline"]("510300", period="m1", start="2026-12-14", end="2026-12-14")
        self.assertEqual(list(out.datetime), ["2026-12-14 09:30", "2026-12-14 09:31"])

    def test_another_security_is_an_error(self):
        bar = (ms("2026-12-11 00:00"), 1, 1, 1, 1, 1, 1)
        self.serve(ths(bar))
        with self.assertRaisesRegex(RuntimeError, "不是请求的 17:600036"):
            self.ns["ths_kline"]("600036")
        self.serve(ths(bar, market="33"))                        # 代码一样、市场不对
        with self.assertRaisesRegex(RuntimeError, "33:600519"):
            self.ns["ths_kline"]("600519")
        self.serve(ths(bar, fields=("1", "7", "8", "9", "11", "19", "13")))      # 量和额换了位置
        with self.assertRaisesRegex(RuntimeError, "列变了"):
            self.ns["ths_kline"]("600519")

    def test_minute_start_before_source_depth_is_not_silently_cut(self):
        """第一根晚于 start 时拿日线核对：少的那几天有成交才是截短；放假、没上市、停牌要照常返回。"""
        bar, day = (ms("2026-10-08 09:31"), 1, 2, 1, 2, 10, 15), lambda d, v: (ms(d + " 00:00"), 1, 2, 1, 2, v, 15)
        mock = self.serve(ths(bar), ths(day("2026-09-30", 10)))
        with self.assertRaisesRegex(ValueError, "最早只给到 2026-10-08，但 2026-09-30 起就有成交"):
            self.ns["ths_kline"]("600519", period="m1", start="2026-09-30")
        probe = json.loads(mock.call_args.kwargs["data"])
        self.assertEqual((probe["time_period"], probe["begin_time"], probe["end_time"]),
                         ("day_1", ms("2026-09-30 00:00"), ms("2026-10-08 00:00") - 1))
        for start, daily in (("2026-10-01", THS_EMPTY), ("2026-06-01", THS_EMPTY), ("2026-06-01", ths(day("2026-06-01", 0)))):
            self.serve(ths(bar), daily)                          # 国庆 / 10-08 才上市 / 停牌期间只有零成交的日线
            self.assertEqual(len(self.ns["ths_kline"]("600519", period="m1", start=start)), 1)
        self.serve(ths(bar), {"status_code": -1})                # 核对不了就不能当成没截短
        with self.assertRaises(RuntimeError):
            self.ns["ths_kline"]("600519", period="m1", start="2026-06-01")

    def test_subtractive_adjustment_below_zero_is_refused(self):
        self.serve(ths((ms("2015-01-05 00:00"), -117, -110, -120, -115, 1, None)))
        with self.assertRaisesRegex(RuntimeError, "≤0"):
            self.ns["ths_kline"]("600519", adjust="qfq")

    def test_bad_arguments(self):
        for args in ({"period": "m2"}, {"adjust": "x"}, {"period": "m5", "adjust": "qfq"},
                     {"start": "2026-12-12", "end": "2026-12-11"}, {"start": "12/11"}):
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.ns["ths_kline"]("600519", **args)
        with self.assertRaises(ValueError):                     # 指数没有复权价
            self.ns["ths_kline"]("sh000300", adjust="qfq")

    def test_empty_is_value_error_and_broken_is_runtime_error(self):
        self.serve({"status_code": 0, "data": {"quote_data": []}})
        with self.assertRaises(ValueError):
            self.ns["ths_kline"]("600519")
        day = (ms("2026-12-11 00:00"), 1, 1, 1, 1, 1, 1)
        for payload in ({"status_code": -1, "data": {}}, ths(day, day), ths(day[:6]),
                        ths((day[0], None, 1, 1, 1, 1, 1)), {"status_code": 0, "data": {"quote_data": "x"}}):
            with self.subTest(payload=str(payload)[:60]):
                self.serve(payload)
                with self.assertRaises(RuntimeError):
                    self.ns["ths_kline"]("600519")


def sse_pcf(day="20261214", count=2, comps=2, code="510300"):
    body = "".join(f"<Component><InstrumentID>60000{i}</InstrumentID><InstrumentName>甲</InstrumentName><Quantity>100</Quantity>"
                   f"<SubstitutionFlag>{i}</SubstitutionFlag><CreationPremiumRate>0.1</CreationPremiumRate>"
                   "<RedemptionDiscountRate>0.2</RedemptionDiscountRate><SubstitutionCashAmount>18150</SubstitutionCashAmount></Component>"
                   for i in range(1, comps + 1))
    return Response(content=(f'<?xml version="1.0" encoding="UTF-8"?><Root xmlns="urn:x"><FundInstrumentID>{code}</FundInstrumentID><TradingDay>{day}</TradingDay>'
                             f"<CreationRedemptionUnit>900000</CreationRedemptionUnit><NAV>4.064</NAV><NAVperCU>3657600</NAVperCU>"
                             f"<EstimatedCashComponent>-12.5</EstimatedCashComponent><RecordNumber>{count}</RecordNumber>"
                             f"<ComponentList>{body}</ComponentList></Root>").encode())


def szse_pcf(day="20261214", code="159919", security_flag=1):
    """字段名和数照 2026-12-14 的 159919 官方清单。"""
    def part(*values):
        tags = ("UnderlyingSecurityID", "UnderlyingSymbol", "ComponentShare", "SubstituteFlag", "PremiumRatio", "DiscountRatio",
                "CreationCashSubstitute", "RedemptionCashSubstitute")
        return "<Component>" + "".join(f"<{t}>{v}</{t}>" for t, v in zip(tags, values)) + "</Component>"
    body = part("159900", "申赎现金", "0.00", 2, 0, 0, "2714049.8000", "1727122.6000") + part("000001", "平安银行", 1600, security_flag, 0.34, 0.1, 0, 0)
    return Response(content=(f'<?xml version="1.0" encoding="UTF-8"?><PCFFile xmlns="http://ts.szse.cn/Fund"><SecurityID>{code}</SecurityID>'
                             f"<CreationRedemptionUnit>900000.00</CreationRedemptionUnit><EstimateCashComponent>2678.74</EstimateCashComponent>"
                             f"<RecordNum>1</RecordNum><TotalRecordNum>2</TotalRecordNum><TradingDay>{day}</TradingDay><NAVperCU>3818129.74</NAVperCU>"
                             f"<NAV>4.2424</NAV><Components>{body}</Components></PCFFile>").encode())


class PcfTests(Base):
    def test_creation_and_redemption_are_separate(self):
        self.serve(szse_pcf())
        out = self.ns["etf_pcf"]("159919", "2026-12-14")
        self.assertEqual(out.loc[0, ["creation_cash", "redemption_cash", "is_cash_row"]].tolist(), [2714049.8, 1727122.6, True])
        self.assertEqual(out.loc[1, ["premium_ratio", "discount_ratio", "is_cash_row"]].tolist(), [0.34, 0.1, False])
        self.serve(sse_pcf())
        out = self.ns["etf_pcf"]("510300")
        self.assertEqual(out.loc[0, ["premium_ratio", "discount_ratio", "creation_cash", "redemption_cash"]].tolist(), [0.1, 0.2, 18150, 18150])

    def test_another_fund_or_day_is_an_error(self):
        for response, code in ((szse_pcf(), "159915"), (szse_pcf(day="20261211"), "159919"), (sse_pcf(), "510500")):
            self.serve(response)
            with self.subTest(code=code), self.assertRaises(RuntimeError):
                self.ns["etf_pcf"](code, "2026-12-14")

    def test_shanghai_basket(self):
        self.serve(sse_pcf())
        out = self.ns["etf_pcf"]("510300")
        self.assertEqual((len(out), out.trading_day[0], out.nav[0], out.estimated_cash[0]), (2, "2026-12-14", 4.064, -12.5))
        self.assertEqual(list(out.substitute_rule), ["允许现金替代", "必须现金替代"])

    def test_unknown_flag_is_not_guessed(self):
        self.serve(sse_pcf(count=3, comps=3))
        out = self.ns["etf_pcf"]("510300")
        self.assertEqual(out.substitute_flag[2], "3")
        self.assertIsNone(out.substitute_rule[2])

    def test_shenzhen_unknown_flag_keeps_raw_code_and_null_rule(self):
        self.serve(szse_pcf(security_flag=9))
        out = self.ns["etf_pcf"]("159919", "2026-12-14")
        self.assertEqual(out.substitute_flag.tolist(), ["2", "9"])
        self.assertEqual(out.substitute_rule.tolist(), ["必须现金替代", None])

    def test_truncated_basket_and_wrong_day(self):
        self.serve(sse_pcf(count=3))
        with self.assertRaises(RuntimeError):
            self.ns["etf_pcf"]("510300")
        self.serve(sse_pcf())
        with self.assertRaisesRegex(ValueError, "沪市没有历史清单"):
            self.ns["etf_pcf"]("510300", "2026-12-11")

    def test_not_published_and_not_an_etf(self):
        self.serve(Response(status=404))
        with self.assertRaises(ValueError):
            self.ns["etf_pcf"]("159919", "2026-12-12")
        busy = '\n({"jsonCallBack":"null","success":"false","error":"系统繁忙...","errorType":"ExceptionInterceptor"})'.encode()
        self.serve(Response(content=busy), sse_pcf(), Response(content=busy))      # 代码不存在：510300 照常取得到
        with self.assertRaisesRegex(ValueError, "没有 510999"):
            self.ns["etf_pcf"]("510999")
        self.serve(Response(content=busy), sse_pcf(), sse_pcf(code="510500"))      # 只是那一下繁忙，再要一次就有了
        with self.assertRaisesRegex(RuntimeError, "可能繁忙"):
            self.ns["etf_pcf"]("510500")
        self.serve(Response(content=busy), Response(content=busy))      # 真的繁忙：不能说成「不是 ETF」
        with self.assertRaises(RuntimeError):
            self.ns["etf_pcf"]("510500")
        self.serve(Response(content=b"<html>" + b"x" * 900))      # 错误页不能说成「不是 ETF」
        with self.assertRaises(RuntimeError):
            self.ns["etf_pcf"]("510300")
        with self.assertRaises(ValueError):
            self.ns["etf_pcf"]("600519")


class SuspensionTests(Base):
    def rows(self, *specs):
        return [{"SECURITY_CODE": c, "SECUCODE": c + ".SZ", "SECURITY_NAME_ABBR": "甲", "TRADE_MARKET": "深交所主板",
                 "SUSPEND_START_DATE": b + " 00:00:00", "SUSPEND_START_TIME": b + " 09:30:00",
                 "SUSPEND_END_TIME": e and e + " 15:00:00", "SUSPEND_EXPIRE": "停牌一天", "SUSPEND_REASON": "公告",
                 "PREDICT_RESUME_DATE": None} for c, b, e in specs]

    def test_keeps_only_those_halted_that_day(self):
        """来源把「那天之后才停的」也一起给，直接用会把 2025 年的停牌算到 2024 年头上。"""
        mock = MagicMock(return_value=self.rows(("000001", "2024-01-05", "2024-01-05"), ("000002", "2025-12-08", "2025-12-12"),
                                                ("000003", "2023-12-01", None), ("000004", "2024-01-02", "2024-01-04")))
        with patch.dict(self.ns, {"_em_datacenter_strict": mock}):
            out = self.ns["suspension_list"]("2024-01-05")
        self.assertEqual(list(out.code), ["000001", "000003"])
        self.assertIn("'2024-01-05'", mock.call_args.args[1])

    def test_repeated_page_is_an_error_and_empty_day_keeps_columns(self):
        row = ("000001", "2024-01-05", "2024-01-05")
        with patch.dict(self.ns, {"_em_datacenter_strict": MagicMock(return_value=self.rows(row, row))}):
            with self.assertRaises(RuntimeError):
                self.ns["suspension_list"]("2024-01-05")
        with patch.dict(self.ns, {"_em_datacenter_strict": MagicMock(return_value=[])}):
            out = self.ns["suspension_list"]("2024-01-06")
        self.assertEqual((len(out), "expected_resume" in out), (0, True))


class NbsTests(Base):
    TREE = {"": [("root", "月度数据", False)], "root": [("p", "价格指数", False), ("i", "工业", False)],
            "p": [("c", "居民消费价格分类指数（上年同月=100）", False)],
            "c": [("c1", "全国居民消费价格分类指数 (上年同月=100)(2021-2025)", True),
                  ("c2", "全国居民消费价格分类指数(上年同月=100)(2026- )", True)], "i": []}

    def fake(self, data):
        def call(path, params=None, body=None):
            if path.endswith("TreeAsync"):
                return [{"_id": i, "name": n, "isLeaf": leaf} for i, n, leaf in self.TREE[params["pid"]]]
            if path.endswith("ByCid"):
                return {"list": [{"_id": "x"}]}
            self.bodies.append(body)
            return data[body["cid"]]
        self.bodies = []
        return patch.dict(self.ns, {"_nbs_call": call})

    @staticmethod
    def cell(code, value, name="居民消费价格指数(上年同月=100)"):
        return {"code": code, "values": [{"value": value, "i_showname": name, "du_name": "无"}]}

    def test_cpi_joins_base_periods_and_skips_unpublished(self):
        data = {"c1": [self.cell("202512MM", "100.2")], "c2": [self.cell("202611MM", "100.6"), self.cell("202612MM", "")]}
        with self.fake(data):
            out = self.ns["nbs_data"]("cpi", "2025-12", "2026-12")
        self.assertEqual(list(zip(out.period, out.value)), [("2025-12", 100.2), ("2026-11", 100.6)])
        self.assertIsNone(out.unit[0])
        self.assertEqual(self.bodies[0]["dts"], ["202512MM-202612MM"])
        self.assertEqual(self.bodies[0]["rootId"], "root")

    def test_errors(self):
        for args in (("nope", "2026-01"), ("cpi", "2026Q1"), ("cpi", "2026-13"), ("cpi", "2026-05", "2026-01"),
                     (["价格指数"], "2026-01")):
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.ns["nbs_data"](*args)
        with self.fake({"c1": [], "c2": []}), self.assertRaises(ValueError):
            self.ns["nbs_data"]("cpi", "2026-12")
        with patch.dict(self.ns, {"_v39_http": MagicMock(return_value=Response(payload={"data": None}))}), self.assertRaises(RuntimeError):
            self.ns["_nbs_call"]("/stream/esData", body={})      # 某一段坏掉不能当成「那段没有数据」
        failed = Response(payload={"success": False, "data": []})
        with patch.dict(self.ns, {"_v39_http": MagicMock(return_value=failed)}), self.assertRaises(RuntimeError):
            self.ns["_nbs_call"]("/stream/esData", body={})
        with self.fake({"c1": [{"code": "202601MM", "values": None}], "c2": []}), self.assertRaisesRegex(RuntimeError, "2026-01"):
            self.ns["nbs_data"]("cpi", "2026-01")
        with self.assertRaisesRegex(RuntimeError, "isLeaf"):
            self.ns["_nbs_leaf"]({"isLeaf": "false"})
        with self.fake({"c1": [self.cell("201001MM", "1")], "c2": []}), self.assertRaises(RuntimeError):
            self.ns["nbs_data"]("cpi", "2026-01")                # 请求区间以外的期
        with self.fake({}), self.assertRaisesRegex(ValueError, "这一级有"):
            self.ns["nbs_data"](["价格指数", "没有这个"], "2026-01", freq="month")

    def test_catalog_lists_children(self):
        with self.fake({}):
            out = self.ns["nbs_catalog"](["价格指数"])
        self.assertEqual(out[["name", "is_leaf"]].values.tolist(), [["居民消费价格分类指数(上年同月=100)", False]])

    def test_period_codes(self):
        for value, freq, expected in (("2026-11", "month", "202611MM"), ("2026Q3", "quarter", "202603SS"), ("2026", "year", "2026YY")):
            self.assertEqual(self.ns["_nbs_period"](value, freq), expected)


class ChinamoneyTests(Base):
    @staticmethod
    def parity(days, total=None, pages=1, columns=("USD/CNY",)):
        return {"head": {"rep_code": "200"}, "data": {"pageTotal": pages, "total": total or len(days), "searchlist": list(columns),
                                                       "head": list(columns)},
                "records": [{"date": d, "values": ["7.01"] * len(columns)} for d in days]}

    def test_long_range_is_sliced_without_gaps(self):
        windows = list(self.ns["_chinamoney_windows"]("2024-01-01", "2026-12-14"))
        self.assertEqual((windows[0][0], windows[-1][1]), ("2024-01-01", "2026-12-14"))
        for (b, e), (b2, _) in zip(windows, windows[1:]):
            self.assertEqual(datetime.fromisoformat(b2) - datetime.fromisoformat(e), timedelta(days=1))
            self.assertLessEqual((datetime.fromisoformat(e) - datetime.fromisoformat(b)).days, 364)

    def test_parity_pages_and_counts(self):
        self.serve(self.parity(["2026-12-11"], total=2, pages=2), self.parity(["2026-12-10"], total=2, pages=2))
        out = self.ns["cny_central_parity"]("2026-12-01", "2026-12-14", ["USD/CNY"])
        self.assertEqual(list(out.date), ["2026-12-10", "2026-12-11"])
        self.serve(self.parity(["2026-12-11"], total=2))
        with self.assertRaises(RuntimeError):
            self.ns["cny_central_parity"]("2026-12-01", "2026-12-14", ["USD/CNY"])
        self.serve(self.parity(["2026-12-11"], total=3, pages=2), self.parity([], total=1, pages=2))      # 总数缩到已读行数
        with self.assertRaisesRegex(RuntimeError, "变成"):
            self.ns["cny_central_parity"]("2026-12-01", "2026-12-14", ["USD/CNY"])

    def test_parity_columns_must_match_request_and_stay_put(self):
        two = ("USD/CNY", "EUR/CNY")
        self.serve(self.parity(["2026-12-11"], total=2, pages=2, columns=two), self.parity(["2026-12-10"], total=2, pages=2, columns=two[::-1]))
        with self.assertRaisesRegex(RuntimeError, "货币对"):
            self.ns["cny_central_parity"]("2026-12-01", "2026-12-14", list(two))
        self.serve(self.parity(["2026-12-11"], columns=("EUR/CNY",)))
        with self.assertRaisesRegex(RuntimeError, "货币对"):
            self.ns["cny_central_parity"]("2026-12-01", "2026-12-14", ["USD/CNY"])

    def test_parity_arguments_and_refusal(self):
        for pairs in ("USD/CNY", [], ["XXX/CNY"]):
            with self.subTest(pairs=pairs), self.assertRaises(ValueError):
                self.ns["cny_central_parity"]("2026-12-01", pairs=pairs)
        refused = self.parity([])
        refused["data"]["flagMessage"] = "只提供一年历史数据查询及下载"
        self.serve(refused)
        with self.assertRaisesRegex(RuntimeError, "只提供一年"):
            self.ns["cny_central_parity"]("2026-12-01", "2026-12-14")

    def test_shibor(self):
        rec = dict({k: "1.5" for k in ("ON", "1W", "2W", "1M", "3M", "6M", "9M", "1Y")}, showDateCN="2026-12-11")
        self.serve({"head": {"rep_code": "200"}, "data": {}, "records": [rec]})
        out = self.ns["shibor_rates"]("2026-12-11", "2026-12-11")
        self.assertEqual((out.date[0], out.on[0], out["1y"][0]), ("2026-12-11", 1.5, 1.5))
        for key in ("total", "totalCount"):
            self.serve({"head": {"rep_code": "200"}, "data": {key: 10}, "records": [rec]})
            with self.assertRaisesRegex(RuntimeError, "应有 10 天"):
                self.ns["shibor_rates"]("2026-12-11", "2026-12-11")
        self.serve({"head": {"rep_code": "200"}, "data": {}, "records": [dict(rec, showDateCN="2020-01-02")]})
        with self.assertRaises(RuntimeError):
            self.ns["shibor_rates"]("2026-12-11", "2026-12-11")


class IndexDailyTests(Base):
    @staticmethod
    def csi(*days, code="000300"):
        return {"code": "200", "data": [{"indexCode": code, "tradeDate": d, "indexNameCn": "沪深300", "open": 1, "high": 3, "low": 1,
                                         "close": 2, "changePct": 0.5, "tradingVol": 100, "tradingValue": 4046.45, "peg": 13.02}
                                        for d in days]}

    def test_csi_phantom_first_row_is_cut(self):
        """中证接口：起始日不是交易日时，把下一交易日的数据冒充成起始日多给一行。函数提前取、再裁掉。"""
        mock = self.serve(self.csi("20261120", "20261204", "20261207"))
        out = self.ns["index_daily"]("000300", "2026-12-05", "2026-12-07")
        self.assertEqual(list(out.date), ["2026-12-07"])
        self.assertEqual((out.amount[0], out.pe_ttm[0]), (404645000000.0, 13.02))
        self.assertLess(mock.call_args.kwargs["params"]["startDate"], "20261201")

    def test_cni_units(self):
        fields = ["timestamp", "current", "high", "open", "low", "close", "chg", "percent", "amount", "volume", "avg"]
        item = ["2026-12-14", 1, 3, 1, 1, 2, 0.1, "0.96%", 5000.5, 123.45, 1]
        good = {"code": 200, "data": {"indexCode": "399001", "item": fields, "data": [item], "indexName": "深证成指"}}
        self.serve(good)
        with self.assertRaisesRegex(RuntimeError, "不是请求的 399006"):
            self.ns["index_daily"]("399006", "2026-12-14", "2026-12-14", "cni")
        self.serve(good)
        out = self.ns["index_daily"]("399001", "2026-12-14", "2026-12-14", "cni")
        self.assertEqual((out.volume[0], out.amount[0], out.change_pct[0], out.pe_ttm[0]), (123450000, 500050000000.0, 0.96, None))
        self.serve({"code": 200, "data": {"indexCode": "399001", "item": fields[::-1], "data": [item], "indexName": "x"}})
        with self.assertRaises(RuntimeError):                    # 列顺序变了不能照旧位置取
            self.ns["index_daily"]("399001", "2026-12-14", "2026-12-14", "cni")

    def test_wrong_index_empty_and_arguments(self):
        self.serve(self.csi("20261214", code="000905"))
        with self.assertRaises(RuntimeError):
            self.ns["index_daily"]("000300", "2026-12-14")
        self.serve({"code": "200", "data": []})
        with self.assertRaises(ValueError):
            self.ns["index_daily"]("399001", "2026-12-14")
        for args in (("000300", "2026-12-14", None, "x"), ("300", "2026-12-14"), ("000300", "2026-12-14", "2026-12-01")):
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.ns["index_daily"](*args)


def nav_page(days, total, money=False):
    return {"ErrCode": 0, "TotalCount": total, "Data": {"SYType": "每万份收益" if money else None, "LSJZList": [
        {"FSRQ": d, "DWJZ": "1.5", "LJJZ": "2.5", "JZZZL": "0.1", "SGZT": "开放申购", "SHZT": "开放赎回", "FHSP": ""} for d in days]}}


HOLDING = ('var apidata={ content:"<div class=\'boxitem w790\'>截止至：<font class=\'px12\'>2026-09-30</font><table><thead><tr>'
           "<th>序号</th><th>股票代码</th><th>股票名称</th><th>占净值<br />比例</th><th>持股数<br />（万股）</th>"
           "<th>持仓市值<br />（万元）</th></tr></thead><tbody><tr><td>1</td><td><a href='//quote.eastmoney.com/unify/r/116.00700'>"
           "00700</a></td><td>腾讯&amp;控股</td><td>9.5%</td><td>1,234.50</td><td>56,789.00</td></tr></tbody></table>"
           '</div>",arryear:[2026,2025],curyear:YEAR};')


class FundTests(Base):
    def test_nav_pages_limit_and_range(self):
        mock = self.serve(nav_page(["2026-12-11", "2026-12-10"], 3), nav_page(["2026-12-09"], 3), name="_fund_get")
        self.assertEqual(len(self.ns["fund_nav"]("110011", start="2026-12-01")), 3)
        self.assertEqual(mock.call_count, 2)
        mock = self.serve(nav_page(["2026-12-11", "2026-12-10"], 3), name="_fund_get")
        out = self.ns["fund_nav"]("110011", limit=1)
        self.assertEqual((len(out), mock.call_count, out.nav[0], out.dividend[0], bool(out.money_fund[0])), (1, 1, 1.5, None, False))

    def test_nav_failures(self):
        for pages in ([nav_page(["2026-12-11"], 2), nav_page([], 2)], [nav_page(["2026-12-11"], 2), nav_page(["2026-12-11"], 2)],
                      [nav_page(["2026-12-11"], 2), nav_page(["2026-12-10"], 3)], [nav_page(["2026-11-30"], 1)],
                      [nav_page(["2026-12-11", "2026-12-10"], 1)]):
            self.serve(*pages, name="_fund_get")
            with self.assertRaises(RuntimeError):
                self.ns["fund_nav"]("110011", start="2026-12-01")
        for page in (nav_page(["2026-12-10", "2026-12-11"], 9), nav_page(["2026-12-11", "2026-12-10"], 1)):      # 乱序、比总数多：截取前就要拦
            self.serve(page, name="_fund_get")
            with self.assertRaises(RuntimeError):
                self.ns["fund_nav"]("110011", limit=1)
        self.serve(nav_page(["2026-12-11"], 2, money=True), nav_page(["2026-12-10"], 2), name="_fund_get")
        with self.assertRaisesRegex(RuntimeError, "收益类型"):
            self.ns["fund_nav"]("000198")
        self.serve(nav_page([], 0), name="_fund_get")
        with self.assertRaises(ValueError):
            self.ns["fund_nav"]("999999")
        with self.assertRaises(ValueError):
            self.ns["fund_nav"]("11")

    def test_money_fund_is_flagged(self):
        self.serve(nav_page(["2026-12-11"], 1, money=True), name="_fund_get")
        self.assertTrue(self.ns["fund_nav"]("000198").money_fund[0])

    def test_holdings(self):
        self.serve(Response(content=HOLDING.replace("YEAR", "2026").encode()), name="_fund_get")
        row = self.ns["fund_holdings"]("110011", 2026).iloc[0]
        self.assertEqual(row[["report_date", "rank", "code", "name", "market", "pct_of_nav", "shares_wan", "value_wan"]].tolist(),
                         ["2026-09-30", 1, "00700", "腾讯&控股", "116", 9.5, 1234.5, 56789.0])
        styled = HOLDING.replace("YEAR", "2026").replace("<tr><td>1", "<tr class='odd'> <td class='x'>1")
        quoted = HOLDING.replace("YEAR", "2026").replace("<div class='boxitem w790'>", '<div class="boxitem w790">')
        for text in (styled, quoted):
            self.serve(Response(content=text.encode()), name="_fund_get")
            self.assertEqual(list(self.ns["fund_holdings"]("110011", 2026).code), ["00700"])
        for bad, why in ((HOLDING.replace("boxitem", "other"), "没有认出季度"), (HOLDING.replace("2026-09-30", "2025-09-30"), "季末"),
                         (HOLDING.replace("2026-09-30", "2026-09-15"), "季末")):
            self.serve(Response(content=bad.replace("YEAR", "2026").encode()), name="_fund_get")
            with self.assertRaisesRegex(RuntimeError, why):
                self.ns["fund_holdings"]("110011", 2026)
        for broken in (HOLDING.replace("<tr><td>1", "<div><td>1"), HOLDING.replace("<td>1</td>", "<td>2</td>")):
            self.serve(Response(content=broken.replace("YEAR", "2026").encode()), name="_fund_get")
            with self.assertRaises(RuntimeError):
                self.ns["fund_holdings"]("110011", 2026)
        self.serve(Response(content=HOLDING.replace("YEAR", "2025").encode()), name="_fund_get")
        with self.assertRaises(ValueError):                      # 来源悄悄换成别的年份
            self.ns["fund_holdings"]("110011", 2026)
        self.serve(Response(content=b'var apidata={ content:"",arryear:[],curyear:2026};'), name="_fund_get")
        self.assertEqual(len(self.ns["fund_holdings"]("000198", 2026)), 0)
        self.serve(Response(content=HOLDING.replace("YEAR", "2026").replace("占净值", "其他").encode()), name="_fund_get")
        with self.assertRaises(RuntimeError):
            self.ns["fund_holdings"]("110011", 2026)

    def test_list_and_rank(self):
        self.serve(Response(content='﻿var r = [["000001","HXCZHH","华夏成长混合","混合型-灵活","H"]];'.encode()), name="_fund_get")
        self.assertEqual(self.ns["fund_list"]().iloc[0][["code", "name", "type"]].tolist(), ["000001", "华夏成长混合", "混合型-灵活"])
        for bad in ('[["A","B","C","D","E"]]', '[["000001","B","C","D","E"],["000001","B","C","D","E"]]'):
            self.serve(Response(content=f"var r = {bad};".encode()), name="_fund_get")
            with self.assertRaises(RuntimeError):
                self.ns["fund_list"]()
        self.serve(Response(content=b"var rankData = {datas:[oops],allRecords:1,pageIndex:1};"), name="_fund_get")
        with self.assertRaises(RuntimeError):
            self.ns["fund_rank"]("index", "1y", 5)
        line = "000001,甲,J,2026-12-11," + ",".join(str(i) for i in range(1, 13)) + ",2001-12-18,1"
        page = "var rankData = {datas:[%s],allRecords:%d,pageIndex:1};"
        self.serve(Response(content=(page % (json.dumps(line), 1)).encode()), name="_fund_get")
        out = self.ns["fund_rank"]("index", "1y", 5)
        self.assertEqual(out.iloc[0][["nav", "chg_1y", "chg_since", "established"]].tolist(), [1, 8, 12, "2001-12-18"])
        for lines in ([line, line], [line, line.replace("000001", "ABC", 1)]):
            self.serve(Response(content=(page % (",".join(json.dumps(x) for x in lines), 2)).encode()), name="_fund_get")
            with self.assertRaises(RuntimeError):
                self.ns["fund_rank"]("index", "1y", 5)
        self.serve(Response(content=(page % (json.dumps(line), 9)).encode()), name="_fund_get")
        with self.assertRaises(RuntimeError):
            self.ns["fund_rank"]("index", "1y", 5)
        for args in (("x",), ("all", "4y"), ("all", "1y", 501)):
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.ns["fund_rank"](*args)


class BackupTests(Base):
    def test_fund_flow(self):
        hist = [{"date": "2026-12-11", "price": "10", "mainNetIn": "5"}, {"date": "2026-12-14", "price": "11", "mainNetIn": "-7"}]
        today = {"stockCode": "sh600519", "mainNetIn": "-7", "superFlow": "-9", "bigFlow": "2", "normalFlow": "3", "smallFlow": "4"}
        five = {"DayMainNetInList": [{"date": "2026-12-14", "mainNetIn": "-7"}]}
        self.serve({"data": {"historyFundFlow": {"oneDayKlineList": hist}, "todayFundFlow": today, "fiveDayFundFlow": five}})
        with self.assertRaisesRegex(RuntimeError, "不是 sh600036"):
            self.ns["fund_flow_tencent"]("600036", 2)
        stale = {"DayMainNetInList": [{"date": "2026-12-15", "mainNetIn": "-7"}]}      # 日线还没更新到当日：同额也不挂
        self.serve({"data": {"historyFundFlow": {"oneDayKlineList": hist}, "todayFundFlow": today, "fiveDayFundFlow": stale}})
        self.assertTrue(self.ns["fund_flow_tencent"]("600519", 2).super_net.isna().all())
        self.serve({"data": {"historyFundFlow": {"oneDayKlineList": hist}, "todayFundFlow": today, "fiveDayFundFlow": five}})
        out = self.ns["fund_flow_tencent"]("600519", 2)
        self.assertEqual((list(out.main_net), out.super_net[1]), ([5, -7], -9))
        self.assertTrue(out.super_net.isna()[0])
        self.serve({"data": {"historyFundFlow": {"oneDayKlineList": hist}, "todayFundFlow": dict(today, mainNetIn="1"), "fiveDayFundFlow": five}})
        self.assertTrue(self.ns["fund_flow_tencent"]("600519", 2).super_net.isna().all())    # 对不上就不硬套四档
        self.serve({"data": {"historyFundFlow": None}})
        with self.assertRaises(ValueError):
            self.ns["fund_flow_tencent"]("600519")
        for args in (("920982",), ("600519", 51)):
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.ns["fund_flow_tencent"](*args)

    def test_boards(self):
        rec = {"code": "pt01801010", "name": "农业", "zdf": "1", "zdf_d5": "1", "zdf_d20": "1", "turnover": "1", "hsl": "1",
               "zljlr": "1", "zljlr_d5": "1", "zljlr_d20": "1", "zgb": "30/100", "lzg": {"code": "sz000001", "name": "甲", "zdf": "10"}}
        self.serve(rank_page(2, [rec, dict(rec, code="pt2", zdf="3", zgb=None, lzg=None)]))
        out = self.ns["board_rank_tencent"]()
        self.assertEqual((out.code[0], out.up_count[1], out.total_count[1], out.leader_name[1]), ("pt2", 30, 100, "甲"))
        self.serve(*[rank_page(2, [rec]), rank_page(2, [])] * 4)
        with self.assertRaises(RuntimeError):
            self.ns["board_rank_tencent"]()
        self.serve({"code": 0, "data": {"area": [{"id": "1", "name": "贵州板块"}], "industry": [{"id": "2", "name": "食品饮料"}],
                                        "plate": [{"id": "2", "name": "食品饮料"}], "concept": None}})
        self.assertEqual(list(self.ns["stock_boards_tencent"]("600519").board_name), ["贵州板块", "食品饮料"])
        self.serve({"code": 0, "data": {"plate": None}})
        with self.assertRaises(ValueError):
            self.ns["stock_boards_tencent"]("920002")
        self.serve({"code": 0, "data": {"boards": []}})
        with self.assertRaises(RuntimeError):
            self.ns["stock_boards_tencent"]("600519")

    def test_limit_pool(self):
        rec = {"secu_code": "sh600818", "secu_name": "ST中路", "last_px": 10, "change": 0.0501, "time": "2026-12-14 09:35:00", "limit_up_days": 2, "num_stocks": 1,
               "is_st": 1, "up_reason": "题材|说明", "plate": [{"secu_name": "自行车"}]}
        self.serve({"code": 200, "data": [rec]})
        self.assertEqual(self.ns["limit_pool_cls"]().iloc[0][["change_pct", "is_st", "limit_up_days", "boards"]].tolist(),
                         [5.01, True, 2, "自行车"])
        self.serve({"code": 200, "data": []})
        self.assertEqual(len(self.ns["limit_pool_cls"]("down")), 0)
        other_day = dict(rec, secu_code="sh600819", time="2026-12-11 09:35:00")
        for payload in ({"code": 500}, {"code": 200}, {"code": 200, "data": [dict(rec, num_stocks=2)]},
                        {"code": 200, "data": [dict(rec, num_stocks=2), dict(other_day, num_stocks=2)]}):
            self.serve(payload)
            with self.subTest(payload=str(payload)[:60]), self.assertRaises(RuntimeError):
                self.ns["limit_pool_cls"]()
        with self.assertRaises(ValueError):
            self.ns["limit_pool_cls"]("zt")

    @staticmethod
    def tdx(*tables):
        return {"ErrorCode": 0, "ResultSets": [{"ColName": names, "Content": rows, "Count": len(rows)} for names, rows in tables]}

    def test_block_trades_read_every_page(self):
        names = ["code", "name", "T004", "T006", "T005", "ClosePrice", "yjl", "T007", "T008"]
        row = ["600519", "甲", "10", "100", "1000", "11", "-9.1", "买", "卖"]
        self.serve(self.tdx((names, [row]), (["page"], [["2"]])), self.tdx((names, [row]), (["page"], [["2"]])))
        out = self.ns["block_trade_tdx"]("2026-12-11")
        self.assertEqual((len(out), out.amount_wan[0], out.premium_pct[0]), (2, 1000, -9.1))
        self.serve(self.tdx((names, [row]), (["page"], [["3"]])), self.tdx((names, [row]), (["page"], [["2"]])))
        with self.assertRaisesRegex(RuntimeError, "页数从 3 变成了 2"):
            self.ns["block_trade_tdx"]("2026-12-11")
        self.serve(self.tdx((names, []), (["page"], [["1"]])))
        with self.assertRaises(ValueError):
            self.ns["block_trade_tdx"]("2026-12-12")
        short = self.tdx((names, [row]), (["page"], [["1"]]))
        short["ResultSets"][0]["Count"] = 2                      # 少给一笔
        self.serve(short)
        with self.assertRaisesRegex(RuntimeError, "自报 2 行"):
            self.ns["block_trade_tdx"]("2026-12-11")
        self.serve(self.tdx((names, [row[:-1]]), (["page"], [["1"]])))
        with self.assertRaises(RuntimeError):
            self.ns["block_trade_tdx"]("2026-12-11")

    def test_dragon_tiger_separates_daily_and_three_day_lists(self):
        seat = ["rq", "gpdm", "gpmc", "dealtype", "deallevel", "sblx", "yyb", "mrje", "mcje"]
        info = (["rq", "sbmc", "zdf", "close_price"], [["2026-12-01", "换手率达20%", "-6", "5"]])
        rows = [["2026-12-01", "002086", "甲", "S", "1", "3r", "机构专用", "1", "2"], ["2026-12-01", "002086", "甲", "B", "1", "dr", "营业部", "3", "4"]]
        self.serve(self.tdx((seat, rows), info))
        out = self.ns["dragon_tiger_tdx"]("002086", "2026-12-01", "2026-12-01")
        self.assertEqual(sorted(zip(out.list_type, out.side, out.buy_amount)), [("三日", "卖", 1), ("当日", "买", 3)])
        self.assertEqual(out.reason[0], "换手率达20%")
        self.serve(self.tdx((seat, [["2026-12-01", "000001"] + rows[0][2:]]), info))
        with self.assertRaises(RuntimeError):
            self.ns["dragon_tiger_tdx"]("002086", "2026-12-01", "2026-12-01")
        self.serve(self.tdx((seat, rows[:1] * 2000), info))
        with self.assertRaisesRegex(RuntimeError, "切短"):
            self.ns["dragon_tiger_tdx"]("002086", "2026-12-01", "2026-12-01")
        self.serve(self.tdx((seat, []), (info[0], [])))
        self.assertEqual(len(self.ns["dragon_tiger_tdx"]("002086", "2026-12-01", "2026-12-01")), 0)

    def test_sse_daily_kline(self):
        bars = [[20261211, 1, 2, 1, 2, 100, 150], [20261214, 2, 3, 2, 3, 200, 500]]
        self.serve({"code": "600519", "total": 2, "kline": bars})
        out = self.ns["sse_daily_kline"]("600519", "2026-12-14")
        self.assertEqual((list(out.date), out.volume[0]), (["2026-12-14"], 200))
        self.serve({"code": "000300", "total": 2, "kline": bars})           # 沪市指数来源按手给量
        self.assertEqual(list(self.ns["sse_daily_kline"]("sh000300").volume), [10000, 20000])
        self.serve({"code": "600519", "total": 3, "kline": bars})
        with self.assertRaises(RuntimeError):
            self.ns["sse_daily_kline"]("600519")
        self.serve({"code": "600519", "total": 2, "kline": bars[:1] * 2})
        with self.assertRaisesRegex(RuntimeError, "重复"):
            self.ns["sse_daily_kline"]("600519")
        self.serve(Response(status=404))
        with self.assertRaises(ValueError):
            self.ns["sse_daily_kline"]("600000")
        with self.assertRaises(ValueError):
            self.ns["sse_daily_kline"]("920982")


LIVE_DATE = os.environ.get("ASTOCK_LIVE_V311")


@unittest.skipUnless(LIVE_DATE, "set ASTOCK_LIVE_V311=<trading day YYYY-MM-DD> to hit real endpoints")
class LiveV311Tests(unittest.TestCase):
    def test_all_new_endpoints_return_rows_with_provenance(self):
        ns, d = load_v311(), LIVE_DATE
        year = int(d[:4])
        calls = [
            ("market_snapshot", lambda: ns["market_snapshot"](), 5000),
            ("market_snapshot cyb", lambda: ns["market_snapshot"]("cyb"), 1000),
            ("ths_kline BSE", lambda: ns["ths_kline"]("920982", start=d, end=d), 1),
            ("ths_kline index", lambda: ns["ths_kline"]("sh000300", start=d, end=d), 1),
            ("ths_kline m5", lambda: ns["ths_kline"]("510300", period="m5", start=d, end=d), 48),
            ("etf_pcf SH", lambda: ns["etf_pcf"]("510300"), 290),
            ("etf_pcf SZ", lambda: ns["etf_pcf"]("159919", d), 290),
            ("suspension_list", lambda: ns["suspension_list"](d), 0),
            ("nbs_data cpi", lambda: ns["nbs_data"]("cpi", f"{year - 1}-01"), 12),
            ("nbs_catalog", lambda: ns["nbs_catalog"]([], "year"), 10),
            ("cny_central_parity", lambda: ns["cny_central_parity"](d, d), 4),
            ("shibor_rates", lambda: ns["shibor_rates"](d, d), 1),
            ("index_daily csi", lambda: ns["index_daily"]("000300", d, d), 1),
            ("index_daily cni", lambda: ns["index_daily"]("399001", d, d, "cni"), 1),
            ("fund_list", lambda: ns["fund_list"](), 20000),
            ("fund_nav", lambda: ns["fund_nav"]("110011", limit=5), 5),
            ("fund_holdings", lambda: ns["fund_holdings"]("110011", year - 1), 40),
            ("fund_rank", lambda: ns["fund_rank"]("index", "1y", 20), 20),
            ("fund_flow_tencent", lambda: ns["fund_flow_tencent"]("600519", 5), 5),
            ("board_rank_tencent", lambda: ns["board_rank_tencent"]("concept"), 500),
            ("stock_boards_tencent", lambda: ns["stock_boards_tencent"]("600519"), 3),
            ("limit_pool_cls", lambda: ns["limit_pool_cls"]("up"), 0),
            ("block_trade_tdx", lambda: ns["block_trade_tdx"](d), 1),
            ("sse_daily_kline", lambda: ns["sse_daily_kline"]("600519", d, d), 1),
            ("dragon_tiger_tdx", lambda: ns["dragon_tiger_tdx"]("002086", "2026-12-01", "2026-12-01"), 10),
        ]
        for name, fetch, least in calls:
            with self.subTest(name=name):
                frame = fetch()
                self.assertGreaterEqual(len(frame), least)
                self.assertTrue({"source", "source_url", "fetched_at"} <= set(frame.columns))

    def test_snapshot_units_are_lots_and_ten_thousand_yuan(self):
        """每个板块都要满足 成交额 ≈ 量 × 100 股 × 现价；单位混了会差 100 倍。"""
        ns = load_v311()
        for board in ("all", "kcb", "cyb", "bj"):
            frame = ns["market_snapshot"](board)
            frame = frame[frame.volume_lot > 0]
            ratio = frame.amount_wan * 1e4 / (frame.volume_lot * 100 * frame.price)
            with self.subTest(board=board):
                self.assertTrue(ratio.between(0.7, 1.4).all(), (ratio.min(), ratio.max()))

    def test_three_sources_agree_on_daily_bars(self):
        """同花顺、上交所、腾讯三家的不复权日线必须对得上（成交量统一成股）。"""
        ns, d = load_v311(), LIVE_DATE
        for code in ("600519", "688981", "300750", "510300"):
            a = ns["ths_kline"](code, start=d, end=d).iloc[0]
            b = ns["sse_daily_kline"](code, d, d).iloc[0]
            c = ns["tencent_kline"](code, start=d, end=d).iloc[0]
            lot = 1 if code.startswith("688") else 100
            with self.subTest(code=code):
                for column in ("open", "high", "low", "close"):
                    self.assertAlmostEqual(a[column], b[column], places=2)
                    self.assertAlmostEqual(a[column], c[column], places=2)
                self.assertLessEqual(abs(a.volume - b.volume), b.volume * 1e-7)      # 同花顺量额只有 8 位有效数字
                self.assertLessEqual(abs(a.volume - c.volume * lot), 100)


if __name__ == "__main__":
    unittest.main()
