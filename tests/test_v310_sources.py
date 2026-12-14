"""Test the V3.10 additions shipped inside SKILL.md: §1.4 tencent_ticks (marker v310-tencent-ticks),
§13.7 futures_kline and the INE first-day check (inside v39-futures), and the Layer 1 renumbering.
V3.10.1: the retrying session both of them use (V39_RETRY_SESSION in v39-helpers), the after-hours check
behind tencent_ticks' attrs["complete"], and a live check of the §1.2 K-line volume units (#57).

Offline: python3 -m unittest discover -s tests -v
Live: ASTOCK_LIVE_V310=1 python3 -m unittest tests.test_v310_sources -v
"""

import ast
import json
import os
import re
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import urllib3
from urllib3.exceptions import ReadTimeoutError

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_v39_sources import (REAL_REQUESTS, SKILL, Response, _block_defining, _marker_code,  # noqa: E402
                              load_shipped_code)

ROOT = Path(__file__).resolve().parents[1]
NEW_ENDPOINTS = ["tencent_ticks", "futures_kline"]
# 新编号 → 该节必须定义的函数（重排后 §1.x 引用靠它核对）
LAYER1 = {"1.1": ("腾讯财经", ["tencent_quote"]), "1.2": ("腾讯 K 线", ["tencent_kline"]),
          "1.3": ("通达信官网盘后包", ["tdx_daily_package"]), "1.4": ("腾讯逐笔", ["tencent_ticks"]),
          "1.5": ("百度股市通", ["baidu_kline_with_ma"]), "1.6": ("新浪复权因子", ["sina_adjust_factor", "apply_adjust"]),
          "1.7": ("mootdx", []), "1.8": ("腾讯全市场快照", ["market_snapshot"]),
          "1.9": ("同花顺 K 线", ["ths_kline"])}


def load_v310():
    ns = load_shipped_code()
    exec(compile(_marker_code("v310-tencent-ticks"), "SKILL.md:v310-tencent-ticks", "exec"), ns)
    return ns


def layer1_sections():
    body = SKILL.split("## Layer 1:", 1)[1].split("\n## Layer 2:", 1)[0]
    parts = re.split(r"^### (1\.\d) ", body, flags=re.M)
    return {parts[i]: parts[i + 1] for i in range(1, len(parts), 2)}


class ShapeTests(unittest.TestCase):
    def test_new_endpoints_defined_wrapped_and_routed(self):
        ns = load_v310()
        table = SKILL.split("## 端点路由速查", 1)[1].split("\n## ", 1)[0]
        for name in NEW_ENDPOINTS:
            with self.subTest(name=name):
                self.assertTrue(callable(ns.get(name)))
                self.assertRegex(_block_defining(name), rf"@_v39_contract\ndef {name}\(")
                self.assertIn(f"`{name}(", table)

    def test_python39_syntax(self):
        code = _marker_code("v310-tencent-ticks")
        self.assertIsNone(re.search(r"\w\s*\|\s*None\b", code), "PEP 604 union breaks Python 3.9")
        ast.parse(code, feature_version=(3, 9))

    def test_layer1_order_and_titles(self):
        sections = layer1_sections()
        self.assertEqual(list(sections), list(LAYER1))
        for num, (title, funcs) in LAYER1.items():
            with self.subTest(section=num):
                self.assertTrue(sections[num].startswith(title), sections[num][:30])
                for func in funcs:
                    self.assertRegex(sections[num], rf"\ndef {func}\(")

    def test_route_table_rows_match_sections(self):
        table = SKILL.split("## 端点路由速查", 1)[1].split("\n## ", 1)[0]
        rows = dict(re.findall(r"^\| (1\.\d) \| `(\w+)\(", table, re.M))
        self.assertEqual(rows, {"1.1": "tencent_quote", "1.2": "tencent_kline", "1.3": "tdx_daily_package",
                                "1.4": "tencent_ticks", "1.5": "baidu_kline_with_ma", "1.6": "sina_adjust_factor",
                                "1.7": "tdx_client", "1.8": "market_snapshot", "1.9": "ths_kline"})

    def test_section_references_point_at_the_defining_section(self):
        """「§1.N `func(`」这类引用重排后最容易指错；文件开头的历史版本说明按约定保留旧编号，不查。"""
        where = {f: num for num, (_, funcs) in LAYER1.items() for f in funcs}
        where["tdx_client"] = "1.7"
        texts = {"SKILL.md": SKILL.split("**使用方式：**", 1)[1]}
        for name in ("README.md", "README_en.md"):
            texts[name] = (ROOT / name).read_text(encoding="utf-8")
        checked = 0
        for name, text in texts.items():
            for num, func in re.findall(r"§ ?(1\.\d)\s*`?(\w+)\(", text):
                if func in where:
                    checked += 1
                    with self.subTest(file=name, ref=f"§{num} {func}"):
                        self.assertEqual(num, where[func])
        self.assertGreater(checked, 15)


def qt_text(symbol="sz000001", stamp="20260922161451", amount="17555", fields=88, after_hours="0.0000"):
    vals = ["1"] * fields
    vals[30] = stamp
    vals[35] = f"11.71/15/{amount}"
    if fields > 58:
        vals[58] = after_hours          # 盘后定价成交额，万元
    return f'v_{symbol}="{"~".join(vals)}";\n'.encode("gbk")


def hms(seconds):
    return f"{seconds // 3600:02d}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}"


def book(n, split=(), drop=()):
    """一份 n 笔的明细：09:30:00 起每 3 秒一笔，金额 1000+i 各不相同。
    split 里的第 i 笔拆成两笔（前一半早 1 秒、600 元，金额合计不变），造腾讯另一份分笔不同的明细（#66）；
    drop 里的序号跳过不给，造那一份明细本身缺笔。"""
    trades = []
    for i in range(n):
        clock, amount = 9 * 3600 + 30 * 60 + 3 * i, 1000 + i
        trades += [(clock - 1, 600), (clock, amount - 600)] if i in split else [(clock, amount)]
    return [f"{seq}/{hms(clock)}/11.70/0.00/1/{amount}/S" for seq, (clock, amount) in enumerate(trades)
            if seq not in drop]


def same_second(volumes, n=250, start=149):
    """n 笔，第 start 笔起 len(volumes) 笔在同一秒（各 volumes 手、一手 100 元），其余同 book(n)。
    腾讯同一秒里有几笔时，各份明细里这几笔的次序和分法未必一样（#66）。"""
    records = []
    for i in range(n):
        if start <= i < start + len(volumes):
            vol = volumes[i - start]
            records.append(f"{i}/{hms(9 * 3600 + 30 * 60 + 3 * start)}/11.70/0.00/{vol}/{100 * vol}/S")
        else:
            records.append(f"{i}/{hms(9 * 3600 + 30 * 60 + 3 * i)}/11.70/0.00/1/{1000 + i}/S")
    return records


def numbered(trades, gaps=None, side="S"):
    """(时间, 手数, 金额) 按先后编号成明细；gaps = {第几笔: 它前面空几个号}，造那一份明细本身缺号、编号和别的副本错开。"""
    out, seq = [], 0
    for i, (clock, vol, amount) in enumerate(trades):
        seq += (gaps or {}).get(i, 0)
        out.append(f"{seq}/{clock}/11.70/0.00/{vol}/{amount}/{side}")
        seq += 1
    return out


def trades_of(records):
    return [(r.split("/")[1], int(r.split("/")[4]), int(r.split("/")[5])) for r in records]


class Payload:
    """原样当接口返回的 JSON（列表这类不是 dict 的 JSON 用它包一层，免得被当成一份明细的记录）。"""
    def __init__(self, value):
        self.value = value


def qts_for(records):
    """收盘后两次一样的快照，当日成交额 = 连续竞价段各笔合计。"""
    total = sum(int(r.split("/")[5]) for r in records if r.split("/")[1] <= "15:00:59")
    return [qt_text(amount=str(total))] * 2


def mingxi_payload(records, params, date):
    """照 getMingxiV2：序号不超过 id 的最近 limit 笔（不给 id 就是最新的），按序号从大到小。"""
    if "id" in params:
        records = [r for r in records if int(r.split("/")[0]) <= params["id"]]
    return {"code": 0, "msg": "", "data": {"data": list(reversed(records[-params["limit"]:])), "date": date}}


GOOD = ["0/09:25:00/11.70/0.00/10/11700/S", "1/09:30:03/11.71/0.01/5/5855/B"]


class TickTests(unittest.TestCase):
    def setUp(self):
        self.ns = load_v310()

    def run_ticks(self, ticks=GOOD, qts=None, code="000001", symbol="sz000001", replicas=None, pick=None,
                  date="20260922"):
        """ticks：一份明细（记录按时间先后）。replicas：腾讯的几份明细，第 k 次逐笔请求落到 replicas[pick(k)]
        （默认轮流）；某一份写成 dict 或 Payload 就原样当返回的 JSON，写成 bytes 就是不是 JSON 的返回。
        date：明细自带的交易日，给列表就按第 k 次请求取。qts：两次行情快照的原始 bytes。"""
        replicas = replicas or [ticks]
        pick = pick or (lambda k: k % len(replicas))
        qts = list(qts or [qt_text(symbol), qt_text(symbol)])
        calls = []

        def fake(url, params=None, **kwargs):
            calls.append((url, params, kwargs))
            if "qt.gtimg.cn" in url:
                return Response(content=qts.pop(0))
            k = sum(1 for c in calls if "qt.gtimg.cn" not in c[0]) - 1
            replica = replicas[pick(k)]
            if isinstance(replica, bytes):
                return Response(content=replica)
            if isinstance(replica, (dict, Payload)):
                return Response(payload=replica.value if isinstance(replica, Payload) else replica)
            day = date[min(k, len(date) - 1)] if isinstance(date, list) else date
            return Response(payload=mingxi_payload(replica, params, day))

        with patch.dict(self.ns, {"_v39_http": MagicMock(side_effect=fake)}), patch("time.sleep") as sleep:
            try:
                frame = self.ns["tencent_ticks"](code)
            finally:                                         # 抛错时也留下等了几次
                self.sleeps = [c[0][0] for c in sleep.call_args_list]
        return frame, calls

    @staticmethod
    def tick_params(calls):
        return [c[1] for c in calls if "qt.gtimg.cn" not in c[0]]

    def test_parses_rows_with_date_code_and_units(self):
        frame, calls = self.run_ticks()
        self.assertEqual(list(frame.columns[:9]), ["date", "code", "time", "seq", "price", "change",
                                                   "volume", "amount", "side"])
        self.assertEqual(frame.date.tolist(), ["2026-09-22"] * 2)
        self.assertEqual(frame.code[0], "sz000001")
        self.assertEqual((frame.time.tolist(), frame.seq.tolist()), (["09:25:00", "09:30:03"], [0, 1]))
        self.assertEqual((frame.price.tolist(), frame.change.tolist()), ([11.70, 11.71], [0.0, 0.01]))
        self.assertEqual((frame.volume.tolist(), frame.amount.tolist()), ([10.0, 5.0], [11700.0, 5855.0]))
        self.assertEqual(frame.side.tolist(), ["S", "B"])
        self.assertEqual(frame.attrs["missing_seq"], [])
        self.assertIs(frame.attrs["complete"], True)        # 没有盘后成交，快照的盘后成交额也是 0
        self.assertIn("getMingxiV2?code=sz000001", frame.source_url[0])
        # 一次要请求几十次：快照和每批逐笔都走复用连接、带重试的会话，单次超时 (5, 15)
        self.assertEqual({id(c[2].get("session")) for c in calls}, {id(self.ns["V39_RETRY_SESSION"])})
        self.assertEqual({c[2].get("timeout") for c in calls}, {(5, 15)})
        # 最早一笔序号是 0，一批就够：第一批不带 id，取最新的 100 笔
        self.assertEqual(self.tick_params(calls), [{"code": "sz000001", "limit": 100, "direction": 1}])

    def test_pages_back_from_the_latest_with_overlap(self):
        """接头区是已取到的第一个整秒分界起的 5 笔（按整秒截断），每批要「序号不超过接头区后面那一笔 + 20」的 100 笔：
        book 每秒一笔，分界是第 2 笔，接头区后面那一笔是第 7 笔，250 笔要 4 次，id 依次是 无 / 176 / 103 / 30。"""
        ticks = book(250)
        frame, calls = self.run_ticks(ticks, qts_for(ticks))
        self.assertEqual([p.get("id") for p in self.tick_params(calls)], [None, 176, 103, 30])
        self.assertEqual(frame.seq.tolist(), list(range(250)))
        self.assertEqual(frame.amount.tolist(), [1000.0 + i for i in range(250)])
        self.assertTrue(frame.time.is_monotonic_increasing and frame.time.is_unique)
        self.assertIs(frame.attrs["complete"], True)

    def test_replicas_that_split_trades_differently_are_joined_without_overlap_or_gap(self):
        """#66：腾讯有几份明细，有的把同一时刻的成交拆成两笔，编号跟着错开。按页号混着取会重发几笔、又缺几笔；
        在整秒分界处按内容接头，整天金额照样对上，序号重新从 0 连续编。"""
        a, b = book(250), book(250, split={100})            # b 把第 100 笔（1100 元）拆成 600 + 500，多一笔
        frame, calls = self.run_ticks(replicas=[a, b], qts=qts_for(a))     # 第 2 批落到 b，正好跨过拆开的那笔
        self.assertEqual(len(self.tick_params(calls)), 4)
        self.assertEqual(len(frame), 251)
        self.assertEqual(frame.seq.tolist(), list(range(251)))
        self.assertEqual(frame.amount.sum(), sum(1000 + i for i in range(250)))
        self.assertIn(600.0, frame.amount.tolist())
        self.assertNotIn(1100.0, frame.amount.tolist())     # 用的是 b 那段，没有和 a 的同一笔重复
        self.assertTrue(frame.time.is_monotonic_increasing and frame.time.is_unique)
        self.assertIs(frame.attrs["complete"], True)

    def test_retries_when_a_batch_cannot_be_joined(self):
        """新一批落到的那份明细，偏偏在接头那几笔分得不一样：接不上就重取（等 0.5 秒），换回能接上的再继续。"""
        a, b = book(250), book(250, split={152})            # 接头区是第 151–155 笔，b 拆了第 152 笔
        frame, calls = self.run_ticks(replicas=[a, b], qts=qts_for(a))
        self.assertEqual([p.get("id") for p in self.tick_params(calls)], [None, 176, 176, 103, 30])
        self.assertEqual(frame.amount.tolist(), [1000.0 + i for i in range(250)])
        self.assertEqual(frame.seq.tolist(), list(range(250)))
        self.assertEqual(self.sleeps, [0.1, 0.5, 0.1, 0.1])

    def test_same_second_trades_in_a_different_order_are_not_mixed(self):
        """#66 审查 P1：同一秒里 7 笔，a 是 1/2/2/2/2/2/3 手、b 是 3/2/2/2/2/2/1 手，金额合计一样。
        第一批（a）的最早 5 笔都落在这一秒里：只按这 5 笔找接头会在 b 里接到第 2 笔，b 的 3 手算进去、a 的 1 手丢了，
        多出 200 元又在原来的核对容差里，查不出。只在整秒分界处接，这一秒整段用同一份。"""
        a, b = same_second([1, 2, 2, 2, 2, 2, 3]), same_second([3, 2, 2, 2, 2, 2, 1])
        frame, _ = self.run_ticks(replicas=[a, b], qts=qts_for(a))
        self.assertEqual(frame.amount.sum(), sum(int(r.split("/")[5]) for r in a))
        self.assertEqual(len(frame), 250)
        self.assertEqual(frame.volume[149:156].tolist(), [3.0, 2.0, 2.0, 2.0, 2.0, 2.0, 1.0])   # 整段是 b 的

    def test_seq_gap_wider_than_the_overlap_still_joins(self):
        """#66 审查 P2：连续竞价最后一笔是 149 号，盘后第一笔是 200 号（中间 50 个号那一份本身没有）。
        游标按接头那几笔的实际序号算，跨过 50 个号也取得到接头；缺号照盘后缺笔记下。
        快照的盘后成交额就是这 99 笔的合计：金额对得上，complete 是 False 只因为有缺号。"""
        ticks = book(150) + [f"{200 + i}/{hms(15 * 3600 + 5 * 60 + 3 * i)}/11.70/0.00/1/{2000 + i}/M" for i in range(99)]
        session = sum(1000 + i for i in range(150))
        after = f"{sum(2000 + i for i in range(99)) / 1e4:.4f}"
        frame, _ = self.run_ticks(ticks, [qt_text(amount=str(session), after_hours=after)] * 2)
        self.assertEqual(len(frame), 249)
        self.assertEqual(frame.attrs["missing_seq"], list(range(150, 200)))
        self.assertIs(frame.attrs["complete"], False)

    def test_boundary_second_is_compared_whole_and_closed_in_both(self):
        """#66 第二轮审查 P1：分界那一秒有 6 笔，只比前 5 笔不够。
        ① b 把那一秒第 6 笔（3 手 300 元）拆成早 1 秒的 2 手和留在原处的 1 手：只比 5 笔会接上，b 的 200 元和 a 的 300 元都算进去；
        ② b 把前一笔的 100 元挪到那一秒末尾、多出第 7 笔：只比 6 笔也会接上，那 100 元丢了。
        两种差额都在「笔数 + 1」元的容差里，核对查不出；分界那一秒要整秒比，而且两份里这一秒都得是完整的。"""
        a = same_second([1, 1, 1, 1, 1, 3], start=151)
        t151, t150 = a[151].split("/")[1], a[150].split("/")[1]
        first = trades_of(a)
        first[156] = (t151, 1, 100)
        first.insert(151, (hms(9 * 3600 + 30 * 60 + 3 * 151 - 1), 2, 200))
        second = trades_of(a)
        second[150] = (t150, 1, int(a[150].split("/")[5]) - 100)
        second.insert(157, (t151, 1, 100))
        total = sum(int(r.split("/")[5]) for r in a)
        for name, b in (("拆到前一秒", numbered(first)), ("挪进这一秒末尾", numbered(second))):
            self.assertEqual(sum(int(r.split("/")[5]) for r in b), total)
            with self.subTest(name):
                frame, calls = self.run_ticks(replicas=[a, b], qts=qts_for(a))
                self.assertEqual(frame.amount.sum(), total)
                self.assertEqual(frame.volume[151:157].tolist(), [1.0, 1.0, 1.0, 1.0, 1.0, 3.0])
                self.assertEqual(len(self.tick_params(calls)), 5)        # 落到 b 那次接不上，重取一次

    def test_boundary_second_too_dense_for_an_anchor_is_an_error(self):
        """#66 第二轮审查 P1：最新 100 笔里前 99 笔在同一秒、最后一笔在下一秒，凑不出 5 笔以上、按整秒截断的接头区：
        不拿一两笔硬接，直接报错。"""
        ticks = same_second([1] * 99, n=200, start=100)
        with self.assertRaisesRegex(RuntimeError, "凑不出"):
            self.run_ticks(ticks, qts_for(ticks))

    def test_cursor_uses_the_latest_batch_numbering(self):
        """#66 第二轮审查 P2：下一轮的接头区正好收在两批的接缝上时，id 要按最近一批的编号算。
        a 在第 207 笔前空了 70 个号；第 201–206 笔同一秒。第一批是 a 的第 200–299 笔，接头区是那 6 笔，
        第二批落到 b（不缺号），只比第 201 笔早给了 3 笔（198–200）。拼完下一轮的接头区是第 199–206 笔，后面那一笔第 207 笔是 a 拿来的：
        按 a 的编号（277）算 id 就又拿到 b 的 198–297，永远接不上；按 b 的编号（207）算才往前翻得动。"""
        trades = [(hms(9 * 3600 + 30 * 60 + 3 * i) if i < 10 else hms(15 * 3600 + 5 * 60 + (i if i < 201 else max(201, i - 5))), 1, 1000 + i)
                  for i in range(300)]
        self.assertEqual({trades[i][0] for i in range(201, 207)}, {trades[201][0]})
        a, b = numbered(trades, {207: 70}), numbered(trades)
        frame, calls = self.run_ticks(replicas=[a, b], pick=lambda k: 0 if k == 0 else 1, qts=qts_for(a))
        self.assertEqual(frame.amount.tolist(), [1000.0 + i for i in range(300)])
        self.assertEqual([p.get("id") for p in self.tick_params(calls)], [None, 297, 227, 154, 81])

    def test_seq_zero_batch_counts_as_earlier_only_in_the_same_second(self):
        """#66 第二轮审查 P3：新一批从第 0 笔起、但第 0 笔比已取到的最早一笔还晚（那一份前面缺了、从晚一点重新编号）：
        不算拿到了更早的明细，重取；不能拿它换掉已取到的那几笔就当翻到头了。"""
        full = book(250)
        late = [f"0/{hms(9 * 3600 + 30 * 60 + 3 * 150 + 1)}/11.70/0.00/1/600/S"] + \
               numbered(trades_of(full[151:]))[:-1]
        late = numbered(trades_of(late))
        frame, calls = self.run_ticks(replicas=[full, late], pick=lambda k: 1 if k == 1 else 0, qts=qts_for(full))
        self.assertEqual(frame.amount.tolist(), [1000.0 + i for i in range(250)])
        self.assertEqual([p.get("id") for p in self.tick_params(calls)][:3], [None, 176, 176])

    def test_mixed_failures_report_cannot_join(self):
        """#66 第二轮审查 P3：前一次拿到了更早的明细、只是接不上，后几次落到前面缺了的那一份：
        报「接不上」，不报「没有更早的明细」。"""
        a, b = book(250), book(250, split={152})
        with self.assertRaisesRegex(RuntimeError, "接不上"):
            self.run_ticks(replicas=[a, b, a[150:]], pick=lambda k: min(k, 2), qts=qts_for(a))

    def test_replica_missing_the_start_is_retried(self):
        """#66 审查 P2：落到的那一份前面缺了（最早只到 150 号），换一份就有：重取，不直接报「不是 0」。"""
        full = book(250)
        frame, calls = self.run_ticks(replicas=[full[150:], full], pick=lambda k: 0 if k <= 1 else 1,
                                      qts=qts_for(full))
        self.assertEqual(frame.amount.tolist(), [1000.0 + i for i in range(250)])
        self.assertEqual([p.get("id") for p in self.tick_params(calls)][:3], [None, 176, 176])

    def test_gives_up_after_retries(self):
        a, b = book(250), book(250, split={152})
        with self.assertRaisesRegex(RuntimeError, "接不上"):
            _, calls = self.run_ticks(replicas=[a, b], pick=lambda k: 0 if k == 0 else 1, qts=qts_for(a))
        retries = self.ns["_TICK_RETRIES"]
        self.assertEqual(retries, 5)
        frame, _ = self.run_ticks(replicas=[a, b], pick=lambda k: 0 if k == 0 or k == 1 + retries else 1,
                                  qts=qts_for(a))           # 最后一次重取接上了：照常取完
        self.assertEqual(len(frame), 250)

    def test_regular_session_gap_is_an_error(self):
        ticks = ["0/09:25:00/11.70/0.00/10/11700/S", "2/09:30:06/11.71/0.01/5/5855/B"]
        with self.assertRaisesRegex(RuntimeError, "缺序号 1–1"):
            self.run_ticks(ticks)
        # 缺的那笔在两批接头附近，也要查出来（#66 第二轮审查 P3）：150 在新一批里面；151 正好在第一批的整秒分界前，
        # 跳过的个数按新一批里的编号算；156 在接头区和后面那一笔之间，后面那一笔照用它自己那一份的编号差
        for gap in (150, 151, 156):
            ticks = book(251, drop={gap})
            with self.subTest(gap=gap), self.assertRaisesRegex(RuntimeError, f"缺序号 {gap}–{gap}"):
                self.run_ticks(ticks, qts_for(ticks))

    def test_after_hours_gap_is_recorded_not_raised(self):
        ticks = GOOD + ["5/15:20:00/11.71/0.00/1/1171/M"]
        frame, _ = self.run_ticks(ticks, [qt_text(after_hours="0.1171")] * 2)
        self.assertEqual(frame.attrs["missing_seq"], [2, 3, 4])
        self.assertEqual((len(frame), frame.seq.tolist()), (3, [0, 1, 5]))
        self.assertIs(frame.attrs["complete"], False)       # 盘后成交额碰巧对上，缺号照样算不完整
        frame, _ = self.run_ticks(ticks, [qt_text(fields=58)] * 2)
        self.assertIs(frame.attrs["complete"], False)       # 快照没有盘后字段也一样：有缺号就是不完整，不是「没法核对」

    def test_earliest_second_with_several_trades_reaches_seq_zero(self):
        """开头那一秒有两笔、已取到的最早一笔是其中第 2 笔：新一批的第 0 笔和它同一秒，也算拿到了更早的明细。"""
        ticks = ["0/09:25:00/11.70/0.00/1/500/M", "1/09:25:00/11.70/0.00/1/600/M"] + \
                [f"{i}/{hms(9 * 3600 + 30 * 60 + 3 * i)}/11.70/0.00/1/{1000 + i}/S" for i in range(2, 101)]
        frame, calls = self.run_ticks(ticks, qts_for(ticks))
        self.assertEqual((len(frame), frame.seq.tolist()[:3]), (101, [0, 1, 2]))
        self.assertEqual(len(self.tick_params(calls)), 2)

    def test_first_record_must_be_seq_zero(self):
        """哪一份都没有更早的明细：重取用完才报错。全天不到 100 笔、又凑不出接头区的，不往前接，直接报错。"""
        ticks = book(100)[1:]
        with self.assertRaisesRegex(RuntimeError, "不是 0"):
            self.run_ticks(ticks, qts_for(ticks))
        self.assertEqual(len(self.sleeps), 1 + self.ns["_TICK_RETRIES"])
        with self.assertRaisesRegex(RuntimeError, "不是 0.*凑不出"):
            self.run_ticks(["1/09:25:00/11.70/0.00/10/11700/S"], [qt_text(amount="11700")] * 2)
        ticks = book(150)[10:]                              # 前 10 笔腾讯那边没有：翻到第 10 笔就到底了
        with self.assertRaisesRegex(RuntimeError, "不是 0"):
            self.run_ticks(ticks, qts_for(ticks))

    def test_seq_or_time_going_backwards_is_an_error(self):
        for ticks in (["0/09:25:00/11.70/0.00/10/11700/S", "0/09:30:03/11.71/0.01/5/5855/B"],
                      ["0/09:30:00/11.70/0.00/10/11700/S", "1/09:25:03/11.71/0.01/5/5855/B"]):
            with self.subTest(ticks=ticks), self.assertRaises(RuntimeError):
                self.run_ticks(ticks)

    def test_amount_witness_when_no_trading_during_fetch(self):
        """收盘后两次快照相同：连续竞价段成交额对不上说明逐笔不全；盘后定价的额不计入。"""
        with self.assertRaisesRegex(RuntimeError, "对不上"):
            self.run_ticks(GOOD, [qt_text(amount="30000")] * 2)
        frame, _ = self.run_ticks(GOOD + ["2/15:05:00/11.71/0.00/100/117100/M"])   # 17555 元只算连续竞价段
        self.assertEqual(len(frame), 3)

    def test_amount_witness_skipped_while_trading(self):
        frame, _ = self.run_ticks(GOOD, [qt_text(amount="9000"), qt_text(amount="30000")])
        self.assertEqual(len(frame), 2)

    def test_amount_witness_tolerance_is_trade_count_plus_one_yuan(self):
        """#66 第二轮：容差是「笔数 + 1」元（每笔金额取整到元），多了少了都算；成交额很小时用原来的 0.1% + 1000 元，取小的。
        大额票原来按 0.1% 能放过几万元的差，接头多算、少算一两笔查不出。"""
        one = ["0/09:25:00/11.70/0.00/10/100000000/S"]          # 1 笔：容差 2 元
        many = book(250)                                         # 250 笔：容差 251 元
        tiny = [f"{i}/{hms(9 * 3600 + 30 * 60 + 3 * i)}/0.01/0.00/1/1/S" for i in range(1200)]   # 1200 笔、每笔 1 元：容差按快照算，约 1000–1002 元
        cases = ((one, 2, True), (one, 3, False), (one, -3, False),
                 (many, 251, True), (many, -251, True), (many, 252, False), (many, -252, False),
                 (tiny, 1000, True), (tiny, -1000, True), (tiny, 1001, False), (tiny, -1003, False))
        for records, diff, ok in cases:
            total = sum(int(r.split("/")[5]) for r in records)
            qts = [qt_text(amount=str(total - diff))] * 2
            with self.subTest(trades=len(records), diff=diff):
                if ok:
                    self.assertEqual(len(self.run_ticks(records, qts)[0]), len(records))
                else:
                    with self.assertRaisesRegex(RuntimeError, "对不上"):
                        self.run_ticks(records, qts)

    def test_closing_auction_until_15_00_59_counts_as_session(self):
        """科创板收盘集合竞价那一笔在 15:00:02，必须算进连续竞价段，否则收盘后的核对会误报。"""
        for close in ("15:00:02", "15:00:59"):          # 15:00:59 是分界：算连续竞价段，不算盘后
            ticks = ["0/09:25:00/11.70/0.00/10/11700/S", f"1/{close}/11.71/0.01/5/5855/M"]
            with self.subTest(close=close):
                frame, _ = self.run_ticks(ticks, [qt_text(amount="17555")] * 2)
                self.assertEqual((len(frame), frame.attrs["complete"]), (2, True))

    def test_complete_checks_after_hours_against_the_snapshot(self):
        """15:31 以后两次快照一致：15:00:59 以后各笔合计与快照的盘后成交额（万元）比，差不超过笔数 + 1 元算对上。"""
        after = ["2/15:05:03/11.71/0.00/100/117100/M", "3/15:29:57/11.71/0.00/1/1171/M"]     # 合计 118271 元
        for after_hours, expected in (("11.8271", True), ("11.8274", True), ("11.8268", True),   # 差 0 / 3 / 3 元
                                      ("11.8275", False), ("11.8267", False), ("0.0000", False)):
            with self.subTest(after_hours=after_hours):
                frame, _ = self.run_ticks(GOOD + after, [qt_text(after_hours=after_hours)] * 2)
                self.assertIs(frame.attrs["complete"], expected)
                self.assertEqual(frame.attrs["missing_seq"], [])
        # 末尾那笔没取到：序号上看不出缺，只有盘后成交额对不上
        frame, _ = self.run_ticks(GOOD + after[:1], [qt_text(after_hours="11.8271")] * 2)
        self.assertEqual((frame.attrs["missing_seq"], frame.attrs["complete"]), ([], False))
        # 15:31:00 整就能核对
        frame, _ = self.run_ticks(GOOD + after, [qt_text(stamp="20260922153100", after_hours="11.8271")] * 2)
        self.assertIs(frame.attrs["complete"], True)

    def test_complete_is_none_when_it_cannot_be_checked(self):
        ticks = GOOD + ["2/15:05:03/11.71/0.00/100/117100/M"]
        cases = {"盘后定价 15:30 前还没结束": [qt_text(stamp="20260922152000", after_hours="11.7100")] * 2,
                 # 深市最后一笔可能正好在 15:30:00，那一刻快照和逐笔可能一起还没更新
                 "15:31 以前": [qt_text(stamp="20260922153059", after_hours="11.7100")] * 2,
                 "取数前那次快照不到 15:31": [qt_text(stamp="20260922153000", after_hours="11.7100"),
                                          qt_text(stamp="20260922153100", after_hours="11.7100")],
                 "取数期间盘后成交额在变": [qt_text(after_hours="1.0000"), qt_text(after_hours="11.7100")],
                 "盘中": [qt_text(amount="9000", after_hours="11.7100"), qt_text(amount="30000", after_hours="11.7100")],
                 "快照没有盘后字段": [qt_text(fields=58)] * 2,
                 "盘后字段认不出": [qt_text(after_hours="-")] * 2}
        for name, qts in cases.items():
            with self.subTest(name):
                frame, _ = self.run_ticks(ticks, qts)
                self.assertIsNone(frame.attrs["complete"])

    def test_trade_date_change_during_fetch_is_an_error(self):
        with self.assertRaisesRegex(RuntimeError, "交易日"):
            self.run_ticks(GOOD, [qt_text(), qt_text(stamp="20260923092600")])
        ticks = book(250)                                    # 明细自带的交易日在翻页途中变了
        with self.assertRaisesRegex(RuntimeError, "取数期间交易日"):
            self.run_ticks(ticks, qts_for(ticks), date=["20260922", "20260923"])

    def test_tick_date_must_match_the_snapshot(self):
        """开盘前腾讯可能还给着上一交易日的明细，快照已经是今天：对不上就报错，不把昨天的逐笔当今天的。"""
        with self.assertRaisesRegex(RuntimeError, "交易日是 2026-09-21"):
            self.run_ticks(GOOD, date="20260921")

    def test_empty_ticks_despite_turnover(self):
        with self.assertRaises(RuntimeError):
            self.run_ticks([], [qt_text()])
        with self.assertRaises(ValueError):                  # 9:25 撮合前
            self.run_ticks([], [qt_text(stamp="20260923091800")])

    def test_no_data_cases_are_value_errors(self):
        for qt in (qt_text(amount="0"), b'v_pv_none_match="1";\n'):
            with self.subTest(qt=qt[:20]), self.assertRaises(ValueError):
                self.run_ticks(GOOD, [qt])

    def test_bse_and_index_rejected_before_network(self):
        guard = MagicMock(side_effect=AssertionError("network"))
        with patch.dict(self.ns, {"_v39_http": guard}):
            for code in ("920185", "bj920982", "sh000001", "000300", "399006", "sz399001"):
                with self.subTest(code=code), self.assertRaises(ValueError):
                    self.ns["tencent_ticks"](code)

    def test_format_changes_are_runtime_errors(self):
        bad_records = ["0/09:25:00/11.70/0.00/10/11700",                # 少一个字段
                       "0/09:25:00/11.70/0.00/10/11700/S/x",            # 多一个字段
                       "0/09:25:00/11.70/0.00/10/11700/X",              # 方向认不出
                       "a/09:25:00/11.70/0.00/10/11700/S",              # 序号不是整数
                       "0/09:25/11.70/0.00/10/11700/S",                 # 时间格式
                       "0/09:60:00/11.70/0.00/10/11700/S",              # 分钟超出范围
                       "0/24:00:00/11.70/0.00/10/11700/S",              # 小时超出范围
                       "0/09:25:00//0.00/10/11700/S"]                   # 价格为空
        one = ["0/09:25:00/11.70/0.00/10/11700/S"]
        bad_payloads = [{"code": -1, "msg": "参数错误"}, {"code": 0, "data": None}, {"code": 0, "data": {"data": "x"}},
                        {"code": 0, "data": {"data": [1, 2]}}, {"code": 0, "data": {"data": one, "date": "bad"}},
                        {"code": 0, "data": {"data": one}}, {"code": False, "data": {"data": one, "date": "20260922"}},
                        {"code": "0", "data": {"data": one, "date": "20260922"}}, Payload([]),
                        b"<html>error</html>"]
        # 快照成交额与记录一致，免得被完整性核对先抛错、遮住格式校验
        for replica in [[r] for r in bad_records] + bad_payloads:
            with self.subTest(replica=str(replica)[:60]), self.assertRaises(RuntimeError):
                self.run_ticks(replicas=[replica], qts=[qt_text(amount="11700")] * 2)
        with self.assertRaisesRegex(RuntimeError, "不是预期格式"):     # 整个返回是 JSON 列表：走响应格式检查
            self.run_ticks(replicas=[Payload([])], qts=[qt_text(amount="11700")] * 2)
        # 要序号不超过 id 的明细，给的却更新：接口不认 id 了，照旧拼会把同一段重复接上
        ticks = book(250)
        stale = mingxi_payload(ticks, {"limit": 100}, "20260922")
        with self.assertRaisesRegex(RuntimeError, "接口可能已变"):
            self.run_ticks(replicas=[ticks, stale], qts=qts_for(ticks))
        for qt in (b'v_sz000001="1~2~3";\n', qt_text(stamp="2026-09-22"), b"<html></html>",
                   qt_text(amount="17555").replace(b"11.71/15/17555", b"11.71/15")):
            with self.subTest(qt=qt[:30]), self.assertRaises(RuntimeError):
                self.run_ticks(GOOD, [qt])

    def test_call_limit(self):
        ticks = book(250)                                   # 要 4 次
        with patch.dict(self.ns, {"_TICK_MAX_CALLS": 3}), self.assertRaisesRegex(RuntimeError, "仍未取完"):
            self.run_ticks(ticks, qts_for(ticks))
        with patch.dict(self.ns, {"_TICK_MAX_CALLS": 4}):
            self.assertEqual(len(self.run_ticks(ticks, qts_for(ticks))[0]), 250)


def kline_text(code, body):
    return f"/*<script>location.href='//sina.com';</script>*/\nvar _{code}=({body});".encode("gbk")


ROWS = ('[{"d":"2026-09-18","o":"3100.000","h":"3120.000","l":"3090.000","c":"3110.000","v":"500","p":"1500","s":"3105.000"},'
        '{"d":"2026-09-21","o":"3110.000","h":"3130.000","l":"3100.000","c":"3120.000","v":"600","p":"1600","s":"0.000"}]')


class FuturesKlineTests(unittest.TestCase):
    def setUp(self):
        self.ns = load_shipped_code()

    def kline(self, content, *args, **kwargs):
        http = MagicMock(return_value=Response(content=content))
        with patch.dict(self.ns, {"_v39_http": http}):
            return self.ns["futures_kline"](*args, **kwargs), http

    def test_parses_filters_and_zero_settle_is_none(self):
        frame, http = self.kline(kline_text("RB0", ROWS), "nf_rb0")
        self.assertIn("var%20_RB0=", http.call_args[0][0])
        self.assertEqual(http.call_args[1]["params"], {"symbol": "RB0"})
        self.assertEqual(frame.date.tolist(), ["2026-09-18", "2026-09-21"])
        self.assertEqual((frame.close.tolist(), frame.open_interest.tolist()), ([3110.0, 3120.0], [1500.0, 1600.0]))
        self.assertEqual(frame.settle[0], 3105.0)
        self.assertTrue(frame.settle.isna()[1])            # 新浪给 0 → None（DataFrame 里是 NaN）
        frame, _ = self.kline(kline_text("RB0", ROWS), "RB0", start="2026-09-19")
        self.assertEqual(frame.date.tolist(), ["2026-09-21"])
        frame, _ = self.kline(kline_text("RB0", ROWS), "RB0", end="20260918")
        self.assertEqual(frame.date.tolist(), ["2026-09-18"])
        frame, _ = self.kline(kline_text("RB0", json.dumps(json.loads(ROWS)[::-1])), "RB0")
        self.assertEqual(frame.date.tolist(), ["2026-09-18", "2026-09-21"])     # 新浪倒序也按日期排好

    def test_fields_map_to_columns_and_range_is_inclusive(self):
        rows = ROWS.replace('"v":"600"', '"v":"0"')          # 成交量 0 是有效值，不能像价格那样变成 None
        frame, http = self.kline(kline_text("RB0", rows), "RB0", start="2026-09-18", end="2026-09-21")
        self.assertEqual(frame.date.tolist(), ["2026-09-18", "2026-09-21"])            # 两端都含
        columns = ["open", "high", "low", "close", "settle", "volume", "open_interest"]
        self.assertEqual(frame.loc[0, columns].tolist(), [3100.0, 3120.0, 3090.0, 3110.0, 3105.0, 500.0, 1500.0])
        self.assertEqual(frame.volume.tolist(), [500.0, 0.0])
        self.assertIs(http.call_args[1]["session"], self.ns["V39_RETRY_SESSION"])    # 偶发握手卡住时自动重试
        self.assertEqual(http.call_args[1]["timeout"], (5, 20))      # 最多请求 4 次，单次超时要短

    def test_no_contract_or_empty_range_is_value_error(self):
        with self.assertRaisesRegex(ValueError, "老合约"):
            self.kline(kline_text("RB1501", "null"), "RB1501")
        with self.assertRaises(ValueError):
            self.kline(kline_text("RB0", ROWS), "RB0", start="2030-01-01")

    def test_bad_arguments_rejected_before_network(self):
        guard = MagicMock(side_effect=AssertionError("network"))
        with patch.dict(self.ns, {"_v39_http": guard}):
            for args, kwargs in ((("600519",), {}), (("RB",), {}), (("RB26011",), {}), (("",), {}),
                                 (("RB0",), {"start": "2026-09-10", "end": "2026-09-01"}),
                                 (("RB0",), {"start": "2026-13-01"})):
                with self.subTest(args=args, kwargs=kwargs), self.assertRaises(ValueError):
                    self.ns["futures_kline"](*args, **kwargs)

    def test_format_changes_are_runtime_errors(self):
        cases = [b"<html>404</html>",
                 kline_text("M0", ROWS),                                   # 变量名是别的合约
                 kline_text("RB0", "[{bad json"),
                 kline_text("RB0", '{"d":"2026-09-18"}'),                  # 不是列表
                 kline_text("RB0", ROWS.replace('"d":"2026-09-21"', '"d":"2026-09-18"')),   # 日期重复
                 kline_text("RB0", ROWS.replace(',"s":"3105.000"', "")),  # 缺结算价字段
                 kline_text("RB0", ROWS.replace('"2026-09-18"', '"20260918x"')),
                 kline_text("RB0", ROWS.replace('"c":"3110.000"', '"c":"abc"'))]
        for content in cases:
            with self.subTest(content=content[-60:]), self.assertRaises(RuntimeError):
                self.kline(content, "RB0")


class IneFirstDayTests(unittest.TestCase):
    def setUp(self):
        self.ns = load_shipped_code()

    def test_before_first_day_is_no_data_without_network(self):
        guard = MagicMock(side_effect=AssertionError("network"))
        with patch.dict(self.ns, {"_v39_http": guard}):
            for path, day in (("future/dailydata/kx", "20180323"), ("future/dailydata/pm", "20200702"),
                              ("option/dailydata/kx", "20210618")):
                with self.subTest(path=path):
                    with self.assertRaisesRegex(ValueError, "起才有"):
                        self.ns["_shfe_json"]("INE", path, day, "o_curinstrument")
                    payload, url = self.ns["_shfe_json"]("INE", path, day, "o_curinstrument", allow_missing=True)
                    self.assertIsNone(payload)
                    self.assertIn(day, url)

    def test_first_day_and_shfe_still_fetch(self):
        body = b'{"o_curinstrument": [{"PRODUCTID": "sc_f"}], "report_date": "%s"}'
        for exchange, path, day in (("INE", "option/dailydata/kx", "20210621"), ("INE", "future/dailydata/kx", "20180326"),
                                    ("SHFE", "future/dailydata/kx", "20020107")):
            http = MagicMock(return_value=Response(content=body % day.encode()))
            with self.subTest(exchange=exchange, day=day), patch.dict(self.ns, {"_v39_http": http}):
                payload, _ = self.ns["_shfe_json"](exchange, path, day, "o_curinstrument")
                self.assertEqual(payload["o_curinstrument"], [{"PRODUCTID": "sc_f"}])
                http.assert_called_once()

    def test_dce_hint_points_at_futures_kline(self):
        with self.assertRaises(ValueError) as caught:
            self.ns["futures_daily"]("2026-09-18", "DCE")
        self.assertIn("futures_kline", str(caught.exception))


class RetrySessionTests(unittest.TestCase):
    """§1.4 逐笔一次要请求 60 次左右、§13.7 新浪偶尔握手卡住：这两处走 V39_RETRY_SESSION（复用连接 + 瞬态错误重试）。"""

    def setUp(self):
        self.ns = load_shipped_code()

    def test_http_helper_sends_through_the_given_session(self):
        session = MagicMock()
        session.request.return_value = Response(content=b"ok")
        no_new_connection = types.SimpleNamespace(request=MagicMock(side_effect=AssertionError("new connection")),
                                                  RequestException=REAL_REQUESTS.RequestException)
        with patch.dict(self.ns, {"requests": no_new_connection}):
            response = self.ns["_v39_http"]("https://example.test/x", params={"a": 1}, session=session)
        self.assertEqual(response.content, b"ok")
        self.assertEqual(session.request.call_args[0], ("GET", "https://example.test/x"))
        self.assertEqual(session.request.call_args[1]["params"], {"a": 1})
        session.request.side_effect = REAL_REQUESTS.ConnectionError("reset")
        with self.assertRaises(RuntimeError):                    # 重试用完仍失败：照旧是「来源坏了」
            self.ns["_v39_http"]("https://example.test/x", session=session)

    def test_retry_session_retries_transient_errors_on_get(self):
        # 只按 urllib3 版本跳过：正常环境里会话被改坏成 None 时，这条照样要报错
        if tuple(int(p) for p in urllib3.__version__.split(".")[:2]) < (1, 26):
            self.skipTest("urllib3 < 1.26 没有重试会话，见下一条测试")
        for url in ("https://web.ifzq.gtimg.cn/appstock/app/dealinfo/getMingxiV2", "https://qt.gtimg.cn/q=sz000001",
                    "https://stock2.finance.sina.com.cn/futures/api/jsonp.php/"):
            retry = self.ns["V39_RETRY_SESSION"].get_adapter(url).max_retries
            with self.subTest(url=url):
                self.assertEqual((retry.total, retry.connect, retry.backoff_factor), (3, 3, 0.6))   # 退避 0 / 1.2 / 2.4 秒
                self.assertTrue(retry.is_retry("GET", 502))
                self.assertTrue(retry.is_retry("GET", 429))
                self.assertFalse(retry.is_retry("GET", 403))        # 403 是风控信号，重试没用
                self.assertFalse(retry.respect_retry_after_header)  # 不按服务端的 Retry-After 干等
                # 握手卡住、等响应头超时在 urllib3 里都报 ReadTimeoutError，要重试（read 不能设成 False）
                retry.increment("GET", url, error=ReadTimeoutError(None, url, "Read timed out."))

    def test_old_urllib3_falls_back_to_a_new_connection_per_request(self):
        """urllib3 < 1.26 没有 allowed_methods：不重试，也不复用连接（同 v3.10.0），模块照常加载。"""
        with patch("urllib3.util.retry.Retry", side_effect=TypeError("unexpected keyword argument 'allowed_methods'")):
            ns = load_shipped_code()
        self.assertIsNone(ns["V39_RETRY_SESSION"])


@unittest.skipUnless(os.environ.get("ASTOCK_LIVE_V310"), "set ASTOCK_LIVE_V310=1 to hit real endpoints")
class LiveV310Tests(unittest.TestCase):
    def test_endpoints_return_rows_with_provenance(self):
        ns = load_v310()
        for name, fetch in (("tencent_ticks", lambda: ns["tencent_ticks"]("000001")),
                            ("futures_kline RB0", lambda: ns["futures_kline"]("RB0", start="2026-01-01")),
                            ("futures_kline M0", lambda: ns["futures_kline"]("M0", start="2026-01-01"))):
            with self.subTest(name=name):
                frame = fetch()
                self.assertGreater(len(frame), 0)
                self.assertTrue({"source", "source_url", "fetched_at"} <= set(frame.columns))
        with self.assertRaises(ValueError):
            ns["futures_daily"]("2018-03-23", "INE")

    def test_kline_volume_units_match_tdx_package(self):
        """§1.2 的单位说明（#57）：K 线量科创板是股、其余是手，非科创板日线是整手取整。
        用倒数第二根日线对照盘后包（单位股）——最新一根可能还在盘中，或当天的盘后包还没发布。"""
        ns = load_v310()
        date = ns["tencent_kline"]("688981", adjust="", count=5)["date"].iloc[-2]
        package = ns["tdx_daily_package"](date)
        for code, market, shares_per_unit in (("688981", "sh", 1), ("588000", "sh", 100),   # 588 是科创板 ETF，按手
                                              ("600519", "sh", 100), ("000001", "sz", 100)):
            with self.subTest(code=code, date=date):
                bars = ns["tencent_kline"](code, adjust="", count=5)
                tencent = float(bars.loc[bars["date"] == date, "volume"].iloc[0])
                official = float(package.loc[(package["market"] == market) & (package["code"] == code), "volume"].iloc[0])
                if shares_per_unit == 1:
                    self.assertEqual(tencent, official)
                else:
                    self.assertLessEqual(abs(tencent * shares_per_unit - official), 99)   # 整手取整，实测差 −52～+50 股


if __name__ == "__main__":
    unittest.main()
