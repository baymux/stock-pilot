"""D09 仅在任务实际应运行的时段记录采样缺口。"""
from datetime import datetime
import unittest

from backend import calendar_cn, schedules
from backend.db import Database


class ScheduledGapTests(unittest.TestCase):
    def setUp(self):
        self.db = Database(":memory:")
        self.addCleanup(self.db.close)
        schedules.save(self.db, {"radar_enabled": True, "radar_interval_sec": 60})

    def claim(self, hour, minute):
        at = datetime(2026, 12, 24, hour, minute, 5, tzinfo=calendar_cn.CN_TZ)
        return schedules.claim(self.db, "radar", at)

    def test_lunch_is_not_an_outage(self):
        self.assertTrue(self.claim(11, 29))
        self.assertFalse(self.claim(12, 0))
        self.assertTrue(self.claim(13, 0))
        self.assertFalse(self.claim(13, 0))
        self.assertEqual(self.db.reviews("job"), [])

    def test_missing_time_on_both_sides_of_lunch(self):
        self.assertTrue(self.claim(11, 25))
        self.assertTrue(self.claim(13, 4))
        self.assertTrue(self.claim(13, 15))
        gaps = [r["payload"]["seconds"] for r in self.db.reviews("job")]
        self.assertEqual(gaps, [660, 540])
