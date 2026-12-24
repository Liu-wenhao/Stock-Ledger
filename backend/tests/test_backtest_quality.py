from dataclasses import replace
from datetime import date, timedelta
import math
import unittest
from unittest.mock import patch

from backtest_fixtures import make_bars, make_snapshot
from app.services import ak_backtest
from app.services.backtest_quality import BacktestOptions, coverage_row, data_fingerprint, normalize_bars, session_days


class BacktestQualityTest(unittest.TestCase):
    def test_options_default_to_current_close_and_explicit_zero_reference(self):
        self.assertEqual(BacktestOptions().execution, "current_close")
        self.assertEqual(BacktestOptions().risk_free_rate_pct, 0)
        self.assertEqual(BacktestOptions(slippage_multiplier=2).slippage_multiplier, 2)

    def test_options_reject_invalid_and_nonfinite_values(self):
        for options in (
            {"execution": "today_open"}, {"risk_free_rate_pct": -6}, {"risk_free_rate_pct": 31},
            {"risk_free_rate_pct": math.nan}, {"risk_free_rate_pct": math.inf},
            {"slippage_multiplier": 0.5}, {"slippage_multiplier": 6}, {"slippage_multiplier": math.nan},
        ):
            with self.subTest(options=options), self.assertRaises(ValueError):
                BacktestOptions(**options)

    def test_normalization_sorts_genuine_prices_and_keeps_zero_volume(self):
        bars = make_bars(3)
        bars[1]["v"] = 0
        rows, invalid, warnings = normalize_bars(list(reversed(bars)))
        self.assertEqual(rows, bars)
        self.assertEqual(invalid, 0)
        self.assertEqual(warnings, [])

    def test_missing_ohlc_and_invalid_ranges_are_not_fabricated(self):
        valid = make_bars(1)[0]
        failures = (
            {"d": valid["d"], "c": 10}, {**valid, "h": 8}, {**valid, "l": 12},
            {**valid, "c": math.nan}, {**valid, "o": 0}, {**valid, "v": -1},
            {**valid, "v": math.inf}, {**valid, "d": "not-a-date"},
        )
        for bar in failures:
            with self.subTest(bar=bar):
                rows, invalid, warnings = normalize_bars([bar])
                self.assertEqual(rows, [])
                self.assertEqual(invalid, 1)
                self.assertTrue(warnings)
                with self.assertRaises(ValueError):
                    ak_backtest._frame("NASDAQ:INTC", [bar])

    def test_duplicate_dates_make_coverage_uncertain(self):
        bar = make_bars(1)[0]
        rows, invalid, warnings = normalize_bars([bar, {**bar, "c": 10.5}])
        self.assertEqual(len(rows), 1)
        self.assertEqual(invalid, 1)
        self.assertIn("重复", warnings[0])

    def test_future_bars_are_excluded_before_quality_validation(self):
        bars = make_bars(3)
        rows, invalid, warnings = normalize_bars([*bars, {"d": "2099-01-01"}], end=date.fromisoformat(bars[1]["d"]))
        self.assertEqual(rows, bars[:2])
        self.assertEqual(invalid, 0)
        self.assertIn("截止日", warnings[0])

    def test_fingerprint_is_stable_but_changes_with_a_price_or_allocation(self):
        self.assertEqual(data_fingerprint({"prices": [10, 11], "stake": 100}), data_fingerprint({"stake": 100, "prices": [10, 11]}))
        self.assertNotEqual(data_fingerprint({"price": 10}), data_fingerprint({"price": 11}))
        self.assertNotEqual(data_fingerprint({"stake": 100}), data_fingerprint({"stake": 101}))

    def test_session_calendar_excludes_weekends_and_exchange_holidays(self):
        self.assertEqual(session_days("us", date(2026, 1, 1), date(2026, 1, 5)), ["2026-01-02", "2026-01-05"])
        with patch("app.services.backtest_quality._calendar", side_effect=RuntimeError("unavailable")):
            with self.assertRaisesRegex(ValueError, "未用自然日"):
                session_days("us", date(2026, 1, 1), date(2026, 1, 5))

    def test_complete_coverage_requires_real_history_and_prestart_warmup(self):
        snapshot = make_snapshot(125)
        row = coverage_row(snapshot, snapshot.symbols[0], snapshot.start, snapshot.end)
        self.assertTrue(row["complete"])
        self.assertEqual(row["warmup_bars"], 120)
        self.assertEqual(row["window_bars"], 5)
        self.assertEqual(row["missing_sessions"], 0)
        self.assertEqual(row["source"], "market_bar")

    def test_one_missing_session_cannot_be_treated_as_cash_or_carried_price(self):
        snapshot = make_snapshot(125)
        symbol = snapshot.symbols[0]
        snapshot.histories[symbol].pop(122)
        row = coverage_row(snapshot, symbol, snapshot.start, snapshot.end)
        self.assertFalse(row["complete"])
        self.assertEqual(row["missing_sessions"], 1)

    def test_short_warmup_is_explicitly_incomplete(self):
        snapshot = make_snapshot(125)
        symbol = snapshot.symbols[0]
        snapshot.histories[symbol].pop(0)
        row = coverage_row(snapshot, symbol, snapshot.start, snapshot.end)
        self.assertFalse(row["complete"])
        self.assertEqual(row["warmup_bars"], 119)

    def test_nontrading_date_is_invalid_even_with_genuine_ohlc(self):
        snapshot = make_snapshot(125)
        symbol = snapshot.symbols[0]
        weekend = snapshot.start
        while weekend.weekday() < 5:
            weekend += timedelta(days=1)
        snapshot.histories[symbol].append({**snapshot.histories[symbol][-1], "d": weekend.isoformat()})
        snapshot.histories[symbol].sort(key=lambda bar: bar["d"])
        row = coverage_row(snapshot, symbol, snapshot.start, snapshot.end)
        self.assertFalse(row["complete"])
        self.assertEqual(row["invalid_bars"], 1)

    def test_source_failure_is_not_hidden_by_available_bars(self):
        snapshot = make_snapshot(125)
        symbol = snapshot.symbols[0]
        snapshot = replace(snapshot, errors={symbol: "source unavailable"})
        self.assertFalse(coverage_row(snapshot, symbol, snapshot.start, snapshot.end)["complete"])

    def test_nontrading_warmup_bar_cannot_count_as_genuine_history(self):
        snapshot = make_snapshot(125)
        symbol = snapshot.symbols[0]
        snapshot.histories[symbol].append({**snapshot.histories[symbol][0], "d": "2023-01-07"})
        snapshot.histories[symbol].sort(key=lambda bar: bar["d"])
        row = coverage_row(snapshot, symbol, snapshot.start, snapshot.end)
        self.assertFalse(row["complete"])
        self.assertEqual(row["invalid_bars"], 1)

    def test_etf_candles_do_not_fabricate_missing_ohlc(self):
        from types import SimpleNamespace

        database = SimpleNamespace(query=lambda *arguments: SimpleNamespace(filter=lambda *conditions: SimpleNamespace(first=lambda: None)))
        with patch.object(ak_backtest, "_backtest_bars", return_value=[{"d": "2026-11-20", "c": 10, "v": 100}]), self.assertRaises(ValueError):
            ak_backtest.backtest_candles(database, "SPY")

    def test_result_dates_convert_utc_fill_timestamps_back_to_the_exchange_day(self):
        self.assertEqual(ak_backtest._trade_day("2026-06-27T03:59:59Z", "us"), "2026-06-26")
        self.assertEqual(ak_backtest._trade_day("2026-06-26T15:59:59Z", "cn"), "2026-06-26")

    def test_sharpe_uses_the_requested_compounded_daily_reference(self):
        values = [101, 99, 102, 103]
        zero = ak_backtest._compare_row("test", "", values, 100, 0)
        reference = ak_backtest._compare_row("test", "", values, 100, 10)
        self.assertEqual(zero["return_pct"], reference["return_pct"])
        self.assertGreater(zero["sharpe"], reference["sharpe"])

    def test_nonfinite_metrics_become_null(self):
        from types import SimpleNamespace

        self.assertIsNone(ak_backtest._metric(SimpleNamespace(value=math.inf), "value"))
        self.assertIsNone(ak_backtest._round(math.nan, 2))

    def test_exported_core_engine_has_the_new_helpers_and_runs(self):
        namespace = {}
        code = ak_backtest.engine_source()
        exec(compile(code, "exported-backtest-engine", "exec"), namespace)
        self.assertEqual(namespace["_build_strategy_class"]().signal_execution, "current_close")
        self.assertEqual(namespace["WARMUP_BARS"], 120)
        self.assertEqual(namespace["_series"]([10, 10], 10), [10.0, 10.0])
        rules = namespace["_alpha_strategies"](make_bars(140), 50, None)
        self.assertEqual(len(rules), 4)
        self.assertEqual(len(namespace["_sell_strategies"](make_bars(140))), 4)


if __name__ == "__main__":
    unittest.main()
