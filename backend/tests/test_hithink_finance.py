import unittest
from datetime import date
from unittest.mock import patch

from app.services import hithink_finance


class HithinkFinanceTest(unittest.TestCase):
    def test_thscode_maps_cn_exchanges_only(self):
        self.assertEqual(hithink_finance.thscode("SSE:600519"), "600519.SH")
        self.assertEqual(hithink_finance.thscode("SZSE:000001"), "000001.SZ")
        self.assertIsNone(hithink_finance.thscode("NASDAQ:AAPL"))
        self.assertIsNone(hithink_finance.thscode("HKEX:00700"))

    def test_disabled_without_api_key(self):
        with patch.object(hithink_finance, "configured", return_value=False):
            self.assertEqual(hithink_finance.fetch_quotes(["SSE:600519"]), {})
            self.assertEqual(hithink_finance.fetch_daily_bars("SSE:600519"), [])
            self.assertEqual(hithink_finance.fetch_financial_fields("SSE:600519"), [])

    def test_quotes_map_snapshot_fields(self):
        payload = {
            "timestamp": 1,
            "item": [{
                "thscode": "600519.SH",
                "last_price": 100.5,
                "prev_price": 99,
                "open_price": 99.5,
                "high_price": 101,
                "low_price": 98.5,
                "volume": 1000,
            }],
        }
        with (
            patch.object(hithink_finance, "configured", return_value=True),
            patch.object(hithink_finance, "_get", return_value=payload),
        ):
            quotes = hithink_finance.fetch_quotes(["SSE:600519", "NASDAQ:AAPL"])
        self.assertIn("SSE:600519", quotes)
        self.assertEqual(quotes["SSE:600519"]["price"], 100.5)
        self.assertNotIn("NASDAQ:AAPL", quotes)

    def test_daily_bars_use_forward_adjust_contract(self):
        payload = {
            "item": [{
                "date_ms": 1764201600000,
                "open_price": 10,
                "high_price": 11,
                "low_price": 9,
                "close_price": 10.5,
                "volume": 200,
                "turnover": 2100,
            }],
        }
        with (
            patch.object(hithink_finance, "configured", return_value=True),
            patch.object(hithink_finance, "_get", return_value=payload) as request,
        ):
            bars = hithink_finance.fetch_daily_bars("SSE:600519", start=date(2026, 11, 1), end=date(2026, 11, 27))
        self.assertEqual(request.call_args.args[0], "/api/a-share/prices/historical")
        self.assertEqual(request.call_args.args[1]["adjust"], "forward")
        self.assertEqual(request.call_args.args[1]["thscode"], "600519.SH")
        self.assertEqual(len(bars), 1)
        self.assertEqual(bars[0]["c"], 10.5)
        self.assertEqual(bars[0]["v"], 200)

    def test_financial_fields_pass_required_period_and_report(self):
        income = {
            "item": [{
                "fiscal_year": 2024,
                "fiscal_period": "FY",
                "operating_income": 100,
                "net_profit": 40,
                "basic_eps": 5.5,
            }],
        }
        calls: list[tuple] = []

        def fake_get(path, params):
            calls.append((path, dict(params)))
            if path.endswith("income-statements"):
                return income
            if path.endswith("balance-sheets") or path.endswith("cash-flow-statements"):
                return {"item": []}
            if path.endswith("indicators"):
                return {
                    "thscode": "600519.SH",
                    "report": params.get("report"),
                    "abilities": [{
                        "ability": "profitability",
                        "indicators": [{"index_id": "sale_gross_margin", "value": "90"}],
                    }],
                }
            if path.endswith("valuations/snapshot"):
                return {"item": [{"pe_ttm": 20.1, "pb_mrq": 8.2, "name": "贵州茅台"}]}
            return {}

        with (
            patch.object(hithink_finance, "configured", return_value=True),
            patch.object(hithink_finance, "_get", side_effect=fake_get),
        ):
            fields = hithink_finance.fetch_financial_fields("SSE:600519")
        statement_calls = [params for path, params in calls if path.endswith("income-statements")]
        indicator_calls = [params for path, params in calls if path.endswith("indicators")]
        self.assertEqual(statement_calls[0]["period"], "annual")
        self.assertEqual(indicator_calls[0]["report"], "2024-4")
        labels = [field["label"] for field in fields]
        self.assertIn("同花顺 · 估值快照", labels)
        self.assertIn("同花顺 · 利润表", labels)
        self.assertIn("同花顺 · 财务指标", labels)

    def test_quote_gap_fill_is_invoked_for_cn_only(self):
        from app.services import data_sources

        with (
            patch.object(data_sources, "_yf_quotes", return_value={}),
            patch("app.services.market._fetch_us_quotes", return_value={}),
            patch("app.services.market._fetch_cn_hk_quotes", return_value={}),
            patch.object(data_sources, "_ak_quote", return_value={}),
            patch("app.services.bars.cn_session_closed", return_value=True),
            patch("app.services.bars.hk_session_closed", return_value=True),
            patch("app.services.price_history.unfinished_session", return_value=None),
            patch("app.services.hithink_finance.configured", return_value=True),
            patch("app.services.hithink_finance.fetch_quotes", return_value={
                "SSE:600519": {"price": 12.3, "prev_close": 12.0, "open": 12.1, "high": 12.5, "low": 11.9},
            }) as hithink,
        ):
            quotes = data_sources._fetch_quotes_uncached(["SSE:600519", "NASDAQ:AAPL"])
        hithink.assert_called_once_with(["SSE:600519"])
        self.assertEqual(quotes["SSE:600519"]["price"], 12.3)


if __name__ == "__main__":
    unittest.main()
