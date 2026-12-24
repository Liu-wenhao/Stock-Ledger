from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from decimal import Decimal
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

from app.services import bars, data_sources, market, quote_cache


class SharedQuoteCacheTest(unittest.TestCase):
    def setUp(self):
        quote_cache._cache.clear()
        quote_cache._inflight.clear()
        settings = patch.object(quote_cache, "get_settings", return_value=SimpleNamespace(quote_cache_seconds=60))
        settings.start()
        self.addCleanup(settings.stop)
        self.addCleanup(quote_cache._cache.clear)
        self.addCleanup(quote_cache._inflight.clear)
        self.day = date(2026, 11, 23)

    def _quotes(self, symbols):
        return {
            symbol: {
                "price": Decimal("11"), "prev_close": Decimal("10"),
                "open": Decimal("10"), "high": Decimal("12"), "low": Decimal("9"),
                "volume": Decimal("200"), "turnover": Decimal("3000"),
                "price_as_of": datetime(2026, 11, 23, 10),
            }
            for symbol in symbols
        }

    def test_google_uses_the_listed_class_a_ticker(self):
        from app.services.market_bars import store_key

        self.assertEqual(market._provider_ticker("GOOGLE"), "GOOGL")
        self.assertEqual(data_sources._yahoo_symbol("GOOGLE"), "GOOGL")
        self.assertEqual(store_key("us", "GOOGLE"), "GOOGL")
        self.assertEqual(market._provider_ticker("NASDAQ:GOOGL"), "GOOGL")

    def test_overlapping_batches_only_fetch_missing_symbols(self):
        with patch.object(data_sources, "_fetch_quotes_uncached", side_effect=self._quotes) as provider:
            first = data_sources.fetch_quotes(["NASDAQ:QQQ", "NASDAQ:INTC"])
            second = data_sources.fetch_quotes(["NASDAQ:INTC", "NASDAQ:AAPL"])
        self.assertEqual(provider.call_count, 2)
        self.assertEqual(provider.call_args_list[1].args[0], ["NASDAQ:AAPL"])
        self.assertEqual(first["NASDAQ:INTC"], second["NASDAQ:INTC"])

    def test_quote_aliases_share_data_but_return_independent_dicts(self):
        with patch.object(data_sources, "_fetch_quotes_uncached", side_effect=self._quotes) as provider:
            first = data_sources.fetch_quotes(["NASDAQ:QQQ", "QQQ"])
            first["QQQ"]["price"] = 99
            second = data_sources.fetch_quotes(["QQQ"])
        provider.assert_called_once_with(["NASDAQ:QQQ"])
        self.assertEqual(first["NASDAQ:QQQ"]["price"], Decimal("11"))
        self.assertEqual(second["QQQ"]["price"], Decimal("11"))

    def test_ttl_expiration_and_explicit_refresh_fetch_new_quotes(self):
        with patch.object(data_sources, "_fetch_quotes_uncached", side_effect=self._quotes) as provider:
            with patch.object(quote_cache.time, "monotonic", return_value=100):
                data_sources.fetch_quotes(["NASDAQ:QQQ"])
            with patch.object(quote_cache.time, "monotonic", return_value=120):
                data_sources.fetch_quotes(["NASDAQ:QQQ"])
                self.assertEqual(provider.call_count, 1)
                market._fetch_global_stock_data_batch(["NASDAQ:QQQ"], force=True)
            with patch.object(quote_cache.time, "monotonic", return_value=181):
                data_sources.fetch_quotes(["NASDAQ:QQQ"])
        self.assertEqual(provider.call_count, 3)

    def test_failure_cooldown_does_not_keep_retrying_empty_quotes(self):
        with patch.object(data_sources, "_fetch_quotes_uncached", return_value={}) as provider:
            for moment in (100, 105, 111):
                with patch.object(quote_cache.time, "monotonic", return_value=moment):
                    self.assertEqual(data_sources.fetch_quotes(["NASDAQ:QQQ"]), {"NASDAQ:QQQ": {}})
        self.assertEqual(provider.call_count, 2)
        self.assertEqual(quote_cache._inflight, {})

    def test_session_day_changes_do_not_reuse_previous_day_quotes(self):
        with (
            patch.object(data_sources, "_fetch_quotes_uncached", side_effect=self._quotes) as provider,
            patch.object(quote_cache, "datetime") as clock,
        ):
            clock.now.return_value = datetime(2026, 11, 23, 10, tzinfo=ZoneInfo("America/New_York"))
            data_sources.fetch_quotes(["NASDAQ:QQQ"])
            clock.now.return_value = datetime(2026, 11, 24, 10, tzinfo=ZoneInfo("America/New_York"))
            data_sources.fetch_quotes(["NASDAQ:QQQ"])
        self.assertEqual(provider.call_count, 2)

    def test_concurrent_callers_share_one_inflight_request(self):
        started = threading.Event()
        release = threading.Event()

        def provider(symbols):
            started.set()
            if not release.wait(2):
                raise AssertionError("provider was not released")
            return self._quotes(symbols)

        with patch.object(data_sources, "_fetch_quotes_uncached", side_effect=provider) as fetch:
            with ThreadPoolExecutor(max_workers=2) as pool:
                first = pool.submit(data_sources.fetch_quotes, ["NASDAQ:QQQ"])
                self.assertTrue(started.wait(2))
                second = pool.submit(data_sources.fetch_quotes, ["NASDAQ:QQQ"])
                release.set()
                self.assertEqual(first.result(timeout=3), second.result(timeout=3))
        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(quote_cache._inflight, {})

    def test_prices_us_chart_and_monitor_reuse_one_quote_fetch(self):
        with (
            patch.object(data_sources, "_fetch_quotes_uncached", side_effect=self._quotes) as provider,
            patch.object(bars, "cash_session_closed", return_value=False),
            patch.object(bars, "us_equity_session_date", return_value=self.day),
        ):
            quotes = market._fetch_global_stock_data_batch(["NASDAQ:QQQ"])
            live = bars.open_session_bars(["NASDAQ:QQQ"])
            chart = bars.chart_session_bar("NASDAQ:QQQ", [{"d": "2026-11-20"}])
        provider.assert_called_once_with(["NASDAQ:QQQ"])
        self.assertEqual(live["QQQ"]["c"], float(quotes["NASDAQ:QQQ"]["price"]))
        self.assertEqual(chart, live["QQQ"])

    def test_prices_cn_chart_and_monitor_reuse_one_quote_fetch(self):
        with (
            patch.object(data_sources, "_fetch_quotes_uncached", side_effect=self._quotes) as provider,
            patch.object(bars, "_local_now", return_value=datetime(2026, 11, 23, 10, tzinfo=ZoneInfo("Asia/Shanghai"))),
        ):
            quotes = market._fetch_global_stock_data_batch(["SSE:512480"])
            live = bars.cn_session_bars(["SSE:512480"])
            chart = bars.chart_session_bar("SSE:512480", [{"d": "2026-11-20"}])
        provider.assert_called_once_with(["SSE:512480"])
        self.assertEqual(live["512480.SS"]["c"], float(quotes["SSE:512480"]["price"]))
        self.assertEqual(live["512480.SS"]["v"], 200)
        self.assertEqual(live["512480.SS"]["dol"], 3000)
        self.assertEqual(chart, live["512480.SS"])

    def test_prices_hk_chart_and_monitor_reuse_one_quote_fetch(self):
        with (
            patch.object(data_sources, "_fetch_quotes_uncached", side_effect=self._quotes) as provider,
            patch.object(bars, "_local_now", return_value=datetime(2026, 11, 23, 10, tzinfo=ZoneInfo("Asia/Hong_Kong"))),
        ):
            quotes = market._fetch_global_stock_data_batch(["HKEX:03121"])
            live = bars.hk_session_bars(["HKEX:03121"])
            chart = bars.chart_session_bar("HKEX:03121", [{"d": "2026-11-20"}])
        provider.assert_called_once_with(["HKEX:03121"])
        self.assertEqual(live["03121.HK"]["c"], float(quotes["HKEX:03121"]["price"]))
        self.assertEqual(live["03121.HK"]["v"], 200)
        self.assertEqual(live["03121.HK"]["dol"], 3000)
        self.assertEqual(chart, live["03121.HK"])

    def test_previous_yahoo_daily_quote_is_not_relabelled_as_today(self):
        old = self._quotes(["NASDAQ:QQQ"])
        old["NASDAQ:QQQ"]["bar_date"] = "2026-11-20"
        with (
            patch.object(data_sources, "_fetch_quotes_uncached", return_value=old),
            patch.object(bars, "cash_session_closed", return_value=False),
            patch.object(bars, "us_equity_session_date", return_value=self.day),
        ):
            self.assertEqual(bars.open_session_bars(["NASDAQ:QQQ"]), {})

    def test_tencent_a_share_volume_and_turnover_keep_original_units(self):
        fields = [""] * 40
        fields[1] = "ETF"
        fields[3], fields[4], fields[5] = "11", "10", "10"
        fields[6], fields[30], fields[33], fields[34], fields[37] = "2", "20261123100000", "12", "9", "0.3"
        response = f'v_sh512480="{"~".join(fields)}";'
        quote = market._parse_tencent_quote(response, "sh512480")
        original = bars._cn_bar_from_quote(response, "sh512480", self.day)
        self.assertEqual(float(quote["volume"]), original["v"])
        self.assertEqual(float(quote["turnover"]), original["dol"])

    def test_large_batches_return_every_quote_even_when_cache_is_bounded(self):
        symbols = [f"NASDAQ:STOCK{index}" for index in range(600)]
        with patch.object(data_sources, "_fetch_quotes_uncached", side_effect=self._quotes) as provider:
            quotes = data_sources.fetch_quotes(symbols)
        self.assertEqual(len(quotes), 600)
        self.assertTrue(all(quote["price"] == Decimal("11") for quote in quotes.values()))
        self.assertLessEqual(len(quote_cache._cache), 512)
        provider.assert_called_once()


if __name__ == "__main__":
    unittest.main()
