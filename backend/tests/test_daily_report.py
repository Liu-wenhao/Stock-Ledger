"""Daily report snapshot and schedule. Does not call Gemini."""

from datetime import datetime
import unittest
from zoneinfo import ZoneInfo

from app.services import daily_report


def _bars(count, price=10.0):
    rows = []
    for index in range(count):
        close = price + index * 0.05
        rows.append(
            {
                "d": f"2024-01-{(index % 28) + 1:02d}",
                "o": close,
                "h": close + 0.4,
                "l": close - 0.4,
                "c": close,
                "v": 1_000_000,
                "dol": close * 1_000_000,
            }
        )
    return rows


class SnapshotTest(unittest.TestCase):
    def test_missing_fields_stay_empty_and_bonds_skip_weights(self):
        holdings = [
            {"symbol": "NASDAQ:AAA", "name": "Alpha", "last_price": 20, "day_change_percent": 1.2, "asset_class": "stock", "market_value": 100, "quantity": 5},
            {"symbol": "NASDAQ:BOND", "name": "债基", "last_price": 10, "day_change_percent": 0, "asset_class": "bond", "market_value": 50, "quantity": 5},
        ]
        book = daily_report.build_market_book(
            "us",
            "美股",
            "USD",
            holdings,
            {"NASDAQ:AAA": _bars(30), "NASDAQ:BOND": _bars(5, 10)},
        )
        symbols = [item["symbol"] for item in book["names"]]
        self.assertEqual(symbols, ["NASDAQ:AAA", "NASDAQ:BOND"])
        stock = book["names"][0]
        bond = book["names"][1]
        self.assertIsNone(bond["rp_weight"])
        self.assertEqual(stock["rp_weight"], 100.0)
        self.assertEqual(book["bonds"], ["BOND"])
        self.assertIsNone(bond["ma20"])
        self.assertIsNone(bond["high_52w"])
        self.assertIsNotNone(stock["ma20"])
        self.assertIsNotNone(stock["atr"])
        self.assertIsNotNone(stock["stop"])
        self.assertIsNone(stock["high_52w"])

    def test_year_range_needs_enough_bars(self):
        measured = daily_report.measure_position(_bars(210), 20)
        self.assertIsNotNone(measured["high_52w"])
        self.assertIsNotNone(measured["low_52w"])

    def test_leverage_only_when_the_holding_says_so(self):
        self.assertTrue(daily_report.is_leveraged("HKEX:07709", "南方东英"))
        self.assertTrue(daily_report.is_leveraged("HKEX:09999", "恒生科技两倍做多"))
        self.assertFalse(daily_report.is_leveraged("NASDAQ:AAPL", "苹果"))
        book = daily_report.build_market_book(
            "hk",
            "港股",
            "HKD",
            [{"symbol": "HKEX:07709", "name": "海力士", "last_price": 14, "asset_class": "stock", "market_value": 1, "quantity": 1}],
            {"HKEX:07709": _bars(30, 14)},
        )
        self.assertEqual(book["leveraged"], ["07709"])
        plain = daily_report.build_market_book(
            "us",
            "美股",
            "USD",
            [{"symbol": "NASDAQ:AAPL", "name": "苹果", "last_price": 20, "asset_class": "stock", "market_value": 1, "quantity": 1}],
            {"NASDAQ:AAPL": _bars(30)},
        )
        self.assertEqual(plain["leveraged"], [])
        prompt = daily_report.render_prompt(
            {"as_of": "2026-12-18", "us10y": None, "markets": [book, plain, {"market": "cn", "label": "A股", "stock_count": 0, "leveraged": [], "names": []}]}
        )
        self.assertIn("07709", prompt)
        self.assertIn("路径损耗", prompt)
        self.assertNotIn("NASA", prompt)
        self.assertNotIn("000660.KS", prompt)

    def test_report_uses_the_chat_api(self):
        self.assertEqual(
            daily_report.report_chat_url("https://nikoapi.xyz"),
            "https://nikoapi.xyz/v1/chat/completions",
        )
        self.assertEqual(
            daily_report.report_chat_url("https://nikoapi.xyz/v1"),
            "https://nikoapi.xyz/v1/chat/completions",
        )
        text = daily_report._chat_text(
            {"choices": [{"message": {"content": "### 执行摘要（2026-12-18）\n正文"}}]}
        )
        self.assertIn("执行摘要", text)
        prompt = daily_report.render_prompt({"as_of": "2026-12-18", "us10y": None, "markets": []})
        self.assertNotIn("Google Search", prompt)
        self.assertIn("今日操作建议", prompt)
        self.assertIn("名称（代码）", prompt)

    def test_advice_shows_the_holding_name(self):
        snapshot = {
            "markets": [
                {"names": [{"ticker": "RKLB", "name": "Rocket Lab"}, {"ticker": "601012", "name": "隆基绿能"}]},
            ]
        }
        text = "### 今日操作建议\n- RKLB：持有\n- **601012：减仓观察**\n### 执行摘要\nRKLB 仍只写代码"
        labeled = daily_report.label_advice(text, snapshot)
        self.assertIn("Rocket Lab（RKLB）：持有", labeled)
        self.assertIn("隆基绿能（601012）：减仓观察", labeled)
        self.assertIn("RKLB 仍只写代码", labeled)
        self.assertEqual(daily_report.label_advice(labeled, snapshot), labeled)

    def test_schedule_waits_until_eight_and_skips_success(self):
        zone = ZoneInfo("Asia/Shanghai")
        before = datetime(2026, 12, 18, 7, 59, tzinfo=zone)
        after = datetime(2026, 12, 18, 8, 0, tzinfo=zone)
        self.assertFalse(daily_report.is_due(before, None))
        self.assertTrue(daily_report.is_due(after, None))
        self.assertTrue(daily_report.is_due(after, "failed"))
        self.assertFalse(daily_report.is_due(after, "ok"))


if __name__ == "__main__":
    unittest.main()
