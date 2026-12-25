"""S06 盘后、周末和跨节假日公告在下一交易日仍须进入复核。"""
import unittest

from backend import tape
from backend.db import Database


class OvernightRiskTests(unittest.TestCase):
    def setUp(self):
        self.db = Database(":memory:")
        self.addCleanup(self.db.close)

    def add(self, event, at, title, seen=None, category="风险"):
        tape.archive(self.db, "M14", event, at, "本地测试", dict(
            title=title, category=category, code="600011"), seen=seen or at)

    def test_weekend_cutoff_and_correction(self):
        def risks(at):
            return tape.risk_announcements(self.db, at[:10], at)

        self.add("old", "2026-12-25 14:59:59", "收盘前")
        self.assertFalse(risks("2026-12-28 10:00:00"))
        self.add("close", "2026-12-25 15:00:00", "收盘时")
        self.add("new", "2026-12-26 10:00:00", "周末", seen="2026-12-28 09:40:00")
        self.add("new", "2026-12-28 09:50:00", "更正为一般事项", category="一般")
        for time, title in [("09:39:59", "收盘时"), ("09:40:00", "周末"), ("09:50:00", "收盘时")]:
            self.assertEqual(risks("2026-12-28 " + time)["600011"]["title"], title)
        self.assertFalse(risks("2026-12-29 09:30:00"))

    def test_holiday_and_future_notice(self):
        self.add("during", "2026-10-03 10:00:00", "长假期间")
        self.add("future", "2026-10-08 11:00:00", "尚未发布", seen="2026-10-08 09:00:00")
        risks = tape.risk_announcements(self.db, "2026-10-08", "2026-10-08 10:00:00")
        self.assertEqual(risks["600011"]["title"], "长假期间")
