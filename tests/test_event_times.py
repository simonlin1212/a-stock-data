"""Run the published event parsers as if the host used UTC, including on Windows."""

import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_v39_sources import Response, _block_defining, _defs_only  # noqa: E402


class UTCHostDatetime(datetime):
    @classmethod
    def fromtimestamp(cls, timestamp, tz=None):
        if tz is None:
            return super().fromtimestamp(timestamp, timezone.utc).replace(tzinfo=None)
        return super().fromtimestamp(timestamp, tz)


def load_source(name):
    ns = {"UA": "test"}
    exec(_defs_only(_block_defining(name)), ns)
    ns.update(datetime=UTCHostDatetime, requests=MagicMock())
    return ns


# 2026-01-05 00:00 and 09:30 in Beijing, in Unix seconds.
MIDNIGHT = 1767542400
OPEN = 1767576600


class EventTimeTests(unittest.TestCase):
    def test_announcement_midnight_does_not_move_to_previous_day(self):
        to_date = load_source("_cninfo_ts_to_date")["_cninfo_ts_to_date"]
        self.assertEqual(to_date(MIDNIGHT * 1000), "2026-01-05")
        self.assertEqual(to_date(MIDNIGHT * 1000 - 1), "2026-01-04")
        self.assertEqual(to_date("2026-01-05 00:00:00"), "2026-01-05")
        self.assertEqual(to_date(None), "")

    def test_telegraph_seconds(self):
        ns = load_source("cls_telegraph")
        ns["requests"].get.return_value = Response(payload={"data": {"roll_data": [{"ctime": MIDNIGHT}, {}]}})
        self.assertEqual([r["time"] for r in ns["cls_telegraph"]()], ["2026-01-05 00:00:00", ""])

    def test_first_limit_up_seconds(self):
        ns = load_source("ths_limit_up_pool")
        ns["requests"].get.return_value = Response(payload={"data": {"info": [{"first_limit_up_time": str(OPEN)}, {}]}})
        self.assertEqual([r["first_time"] for r in ns["ths_limit_up_pool"]("20260105")], ["09:30:00", ""])

    def test_irm_question_milliseconds(self):
        ns = load_source("cninfo_irm")
        ns["requests"].post.side_effect = [
            Response(payload={"data": [{"secid": "test"}]}),
            Response(payload={"rows": [{"pubDate": MIDNIGHT * 1000}, {}]}),
        ]
        self.assertEqual([r["ask_time"] for r in ns["cninfo_irm"]("002594")], ["2026-01-05 00:00", ""])
