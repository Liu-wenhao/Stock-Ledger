from datetime import date, datetime
from zoneinfo import ZoneInfo
import unittest

from app.services.sentiment import arms_due

SH = ZoneInfo("Asia/Shanghai")
ET = ZoneInfo("America/New_York")


class ArmsScheduleTest(unittest.TestCase):
    def test_cn_snapshots_follow_the_shanghai_clock(self):
        cases = [
            (datetime(2026, 12, 14, 9, 59, tzinfo=SH), (date(2026, 12, 11), "1530")),
            (datetime(2026, 12, 14, 10, 0, tzinfo=SH), (date(2026, 12, 14), "1000")),
            (datetime(2026, 12, 14, 11, 39, tzinfo=SH), (date(2026, 12, 14), "1000")),
            (datetime(2026, 12, 14, 11, 40, tzinfo=SH), (date(2026, 12, 14), "1140")),
            (datetime(2026, 12, 14, 14, 30, tzinfo=SH), (date(2026, 12, 14), "1430")),
            (datetime(2026, 12, 14, 15, 30, tzinfo=SH), (date(2026, 12, 14), "1530")),
            (datetime(2026, 12, 14, 20, 0, tzinfo=SH), (date(2026, 12, 14), "1530")),
        ]
        for moment, expected in cases:
            self.assertEqual(arms_due("cn", moment), expected, moment.isoformat())

    def test_us_adds_a_2330_snapshot_and_keeps_the_close(self):
        self.assertEqual(
            arms_due("us", datetime(2026, 12, 14, 23, 29, tzinfo=SH)),
            None,
        )
        self.assertEqual(
            arms_due("us", datetime(2026, 12, 14, 23, 30, tzinfo=SH)),
            (date(2026, 12, 14), "2330"),
        )
        self.assertEqual(
            arms_due("us", datetime(2026, 12, 15, 0, 10, tzinfo=SH)),
            (date(2026, 12, 14), "2330"),
        )
        self.assertEqual(
            arms_due("us", datetime(2026, 12, 14, 10, 0, tzinfo=ET)),
            None,
        )
        self.assertEqual(
            arms_due("us", datetime(2026, 12, 14, 10, 30, tzinfo=ET)),
            (date(2026, 12, 14), "2330"),
        )
        self.assertEqual(
            arms_due("us", datetime(2026, 12, 14, 17, 30, tzinfo=ET)),
            (date(2026, 12, 14), "pm"),
        )
        self.assertEqual(
            arms_due("us", datetime(2026, 12, 12, 23, 30, tzinfo=SH)),
            (date(2026, 12, 11), "pm"),
        )


if __name__ == "__main__":
    unittest.main()
