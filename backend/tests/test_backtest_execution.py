from copy import deepcopy
from datetime import date
from types import SimpleNamespace
import math
import unittest
from unittest.mock import Mock, patch

import akquant as aq
from akquant import Strategy
from akquant.backtest.fill_mode import CurrentClose
import pandas as pd

from backtest_fixtures import make_bars
from app.services import ak_backtest
from app.services.backtest_quality import BacktestOptions


def forced_rules(rows, *arguments, **options):
    return [{"id": "ma_crossover_v1", "name": "均线交叉", "ready": True}]


class BacktestExecutionTest(unittest.TestCase):
    def _run_one(self, bars, *, execution="current_close", end_index=None):
        end_index = len(bars) - 1 if end_index is None else end_index
        with (
            patch.object(ak_backtest, "_alpha_strategies", side_effect=forced_rules),
            patch.object(ak_backtest, "_fresh_sells", return_value=([], set())),
            patch.object(ak_backtest._Strategy, "_broken", return_value=""),
            patch.object(ak_backtest._Strategy, "_trail", return_value=""),
            patch.object(ak_backtest._Strategy, "_time_stop", side_effect=lambda rule, entry, close, held, atr: "测试离场" if held >= 3 else ""),
        ):
            return ak_backtest._one(
                None, "NASDAQ:INTC", None, "us", date.fromisoformat(bars[120]["d"]),
                date.fromisoformat(bars[end_index]["d"]), 1000, risk_base=1000,
                options=BacktestOptions(execution=execution), frozen_bars=bars,
            )

    def _gapped_bars(self, count=125):
        bars = make_bars(count)
        for index in range(121, len(bars)):
            bars[index].update(o=13.0, h=14.0, l=12.0, c=13.0)
        bars[124].update(o=15.0, h=16.0, l=12.0, c=13.0)
        return bars

    def test_short_evaluation_uses_prestart_history_instead_of_repeating_120_day_warmup(self):
        item = self._run_one(make_bars(125))
        self.assertEqual(item["error"], "")
        self.assertEqual(len(item["curve"]), 5)
        self.assertEqual(len(item["trades"]), 1)
        self.assertEqual(len(item["hold_curve"]), 5)
        self.assertLess(item["hold_curve"][sorted(item["hold_curve"])[1]], 1000)

    def test_next_open_uses_actual_gap_price_and_separate_signal_and_fill_dates(self):
        bars = self._gapped_bars()
        item = self._run_one(bars, execution="next_open")
        self.assertEqual(item["error"], "")
        trade = item["trades"][0]
        self.assertEqual(trade["signal"], bars[120]["d"])
        self.assertEqual(trade["entry"], bars[121]["d"])
        self.assertEqual(trade["exit_signal"], bars[123]["d"])
        self.assertEqual(trade["exit"], bars[124]["d"])
        self.assertAlmostEqual(trade["entry_price"], 13.0026, places=4)
        self.assertAlmostEqual(trade["exit_price"], 14.997, places=4)
        self.assertEqual(ak_backtest._trade_day(trade["entry_at"], "us"), trade["entry"])
        self.assertIn(bars[-1]["d"], item["curve"])

    def test_current_close_is_the_default_same_day_fill(self):
        bars = self._gapped_bars()
        trade = self._run_one(bars)["trades"][0]
        self.assertEqual(trade["signal"], trade["entry"])
        self.assertEqual(trade["entry"], bars[120]["d"])
        self.assertEqual(trade["exit_signal"], trade["exit"])
        self.assertAlmostEqual(trade["entry_price"], 10.002, places=4)

    def test_post_cutoff_prices_do_not_change_trades_or_equity(self):
        bars = self._gapped_bars(130)
        original = self._run_one(bars, end_index=124)
        changed = deepcopy(bars)
        for bar in changed[125:]:
            bar.update(o=1000, h=1500, l=500, c=1200)
        future = self._run_one(changed, end_index=124)
        self.assertEqual(original["trades"], future["trades"])
        self.assertEqual(original["curve"], future["curve"])
        self.assertEqual(original["hold_curve"], future["hold_curve"])

    def test_daily_end_boundary_includes_the_final_local_session_in_all_markets(self):
        for market, symbol in (("us", "NASDAQ:INTC"), ("cn", "SSE:600000"), ("hk", "HKEX:00700")):
            with self.subTest(market=market):
                bars = make_bars(125, market)
                result = aq.run_backtest(
                    data=ak_backtest._frame(symbol, bars), strategy=ak_backtest._HoldStrategy(),
                    start_time=bars[120]["d"], end_time=bars[-1]["d"],
                    **ak_backtest._engine_kwargs(market, symbol, 10000, BacktestOptions()),
                )
                curve = ak_backtest._result_curve(result, date.fromisoformat(bars[120]["d"]), date.fromisoformat(bars[-1]["d"]), market)
                self.assertEqual(list(curve), [bar["d"] for bar in bars[120:]])
                self.assertTrue((result.executions_df["quantity"] > 0).any())

    def test_total_fees_include_an_open_buy_and_are_not_only_closed_lot_costs(self):
        bars = make_bars(122)
        with patch.object(ak_backtest, "_alpha_strategies", side_effect=forced_rules):
            item = ak_backtest._one(
                None, "NASDAQ:INTC", None, "us", date.fromisoformat(bars[120]["d"]),
                date.fromisoformat(bars[-1]["d"]), 1000, frozen_bars=bars,
            )
        self.assertEqual(item["trades"], [])
        self.assertGreater(item["total_fees"], 0)
        self.assertLess(item["end_value"], 1000)

    def test_hold_baseline_retries_an_unaffordable_gap_without_fake_fills(self):
        item = self._run_one(self._gapped_bars(), execution="next_open")
        self.assertTrue(any("买入不动基准" in warning for warning in item["warnings"]))
        self.assertEqual(item["hold_curve"][sorted(item["hold_curve"])[1]], 1000)
        self.assertNotEqual(item["hold_curve"][sorted(item["hold_curve"])[2]], 1000)

    def test_zero_volume_prohibits_decision_and_fill(self):
        bars = make_bars(125)
        for bar in bars:
            bar["v"] = 0
        with patch.object(ak_backtest, "_alpha_strategies") as rules:
            item = ak_backtest._one(
                None, "NASDAQ:INTC", None, "us", date.fromisoformat(bars[120]["d"]),
                date.fromisoformat(bars[-1]["d"]), 1000, frozen_bars=bars,
            )
        rules.assert_not_called()
        self.assertEqual(item["trades"], [])
        self.assertEqual(item["end_value"], 1000)

    def test_history_contains_the_current_bar_once_even_if_closes_repeat(self):
        class HistoryProbe(Strategy):
            def __init__(self):
                super().__init__()
                self.sizes = []

            def on_bar(self, bar):
                history = self.get_history(140, bar.symbol, "close")
                self.sizes.append(sum(math.isfinite(value) for value in ak_backtest._series(history, bar.close)))

        bars = make_bars(125)
        strategy = HistoryProbe()
        aq.run_backtest(
            data=ak_backtest._frame("NASDAQ:INTC", bars), strategy=strategy,
            start_time=bars[120]["d"], end_time=bars[-1]["d"],
            **ak_backtest._engine_kwargs("us", "NASDAQ:INTC", 1000, BacktestOptions()),
        )
        self.assertEqual(strategy.sizes, [121, 122, 123, 124, 125])

    def test_rejected_close_and_trim_reset_state_even_with_synchronous_order_callbacks(self):
        strategy = ak_backtest._Strategy()
        strategy.state["NASDAQ:INTC"] = {"closing": False, "sold_15": False, "sold_25": False}
        strategy.get_position = Mock(return_value=30)
        strategy.cancel_all_orders = Mock()
        rejected = SimpleNamespace(symbol="NASDAQ:INTC", side="Sell", status="Rejected", filled_quantity=0)
        strategy.sell = Mock(side_effect=lambda **options: strategy.on_order(rejected))
        strategy._book_flat("NASDAQ:INTC")
        self.assertFalse(strategy.state["NASDAQ:INTC"]["closing"])
        strategy._trim("NASDAQ:INTC", 30, 0.5, second_target=True)
        self.assertFalse(strategy.state["NASDAQ:INTC"]["sold_15"])
        self.assertFalse(strategy.state["NASDAQ:INTC"]["sold_25"])

    def test_partial_fills_use_weighted_actual_cost_and_flat_exit_starts_cooldown(self):
        class TrackingStrategy(ak_backtest._Strategy):
            signal_execution = "next_open"

            def __init__(self):
                super().__init__()
                self.observations = []

            def on_trade(self, trade):
                super().on_trade(trade)
                self.observations.append((str(trade.side).lower(), deepcopy(self.state.get(trade.symbol)), dict(self.cooldown)))

        bars = make_bars(134)
        for bar in bars:
            bar["v"] = 100
        bars[122].update(o=10.5, h=11.5, l=9.5, c=10.5)
        strategy = TrackingStrategy()
        with (
            patch.object(ak_backtest, "_alpha_strategies", side_effect=forced_rules),
            patch.object(ak_backtest, "_fresh_sells", return_value=([], set())),
            patch.object(strategy, "_broken", return_value=""),
            patch.object(strategy, "_trail", return_value=""),
            patch.object(strategy, "_time_stop", side_effect=lambda rule, entry, close, held, atr: "测试离场" if held >= 2 else ""),
        ):
            result = aq.run_backtest(
                data=ak_backtest._frame("NASDAQ:INTC", bars), strategy=strategy,
                start_time=bars[120]["d"], end_time=bars[-1]["d"],
                **ak_backtest._engine_kwargs("us", "NASDAQ:INTC", 1000, BacktestOptions(execution="next_open")),
            )
        first, second = strategy.observations[:2]
        self.assertEqual(first[1]["shares"], 5)
        self.assertEqual(second[1]["shares"], 10)
        self.assertAlmostEqual(second[1]["entry"], (10.002 + 10.5021) / 2)
        self.assertAlmostEqual(first[1]["init_entry"], 10.002)
        self.assertAlmostEqual(second[1]["init_entry"], first[1]["init_entry"])
        self.assertAlmostEqual(first[1]["atr0"], 2)
        sells = [row for row in strategy.observations if "sell" in row[0]]
        self.assertIsNotNone(sells[0][1])
        self.assertIsNone(sells[1][1])
        self.assertEqual(sells[1][2]["NASDAQ:INTC"], 5)
        events = ak_backtest._fill_events(result, strategy.fill_log, "us")
        first_flat = next(row["day"] for row in events if row["side"] == "sell" and row["day"] == bars[124]["d"])
        later_buys = [row for row in events if row["side"] == "buy" and row["day"] > first_flat]
        self.assertTrue(later_buys)
        dates = [bar["d"] for bar in bars]
        self.assertGreaterEqual(dates.index(later_buys[0]["signal"]) - dates.index(first_flat), 6)

    def test_next_open_excursions_include_entry_day_exclude_exit_day_and_use_signal_atr(self):
        bars = make_bars(125)
        bars[121].update(h=20, l=8)
        bars[123].update(h=1000, l=0.01)
        moment = lambda day: pd.Timestamp(day + " 23:59:59", tz="America/New_York")
        fills = [
            {"timestamp": moment(bars[121]["d"]), "signal_timestamp": moment(bars[120]["d"]), "side": "buy", "quantity": 10, "price": 10, "tag": "均线交叉"},
            {"timestamp": moment(bars[123]["d"]), "signal_timestamp": moment(bars[122]["d"]), "side": "sell", "quantity": 10, "price": 11, "tag": "离场"},
        ]
        result = SimpleNamespace(trades_df=pd.DataFrame([{
            "entry_time": fills[0]["timestamp"], "exit_time": fills[1]["timestamp"],
            "pnl": 12, "commission": 2, "net_pnl": 10, "quantity": 10,
        }]))
        frame = ak_backtest._frame("NASDAQ:INTC", bars)
        cycle = ak_backtest._cycle_rows(result, frame, execution="next_open", fills=fills)[0]
        self.assertAlmostEqual(cycle["mae"], 0.5)
        self.assertAlmostEqual(cycle["mfe"], 2.5)
        self.assertEqual(cycle["held"], 2)
        self.assertGreater(ak_backtest._cycle_rows(result, frame, execution="current_close", fills=fills)[0]["mfe"], 200)

    def test_a_share_profile_enforces_same_day_t_plus_one_and_lots(self):
        class SettlementProbe(Strategy):
            def on_bar(self, bar):
                if self.get_position(bar.symbol) > 0:
                    self.sell(symbol=bar.symbol, quantity=100, fill_mode=CurrentClose())
                elif not getattr(self, "submitted", False):
                    self.submitted = True
                    self.buy(symbol=bar.symbol, quantity=100, fill_mode=CurrentClose())

            def on_trade(self, trade):
                if "buy" in str(trade.side).lower():
                    self.sell(symbol=trade.symbol, quantity=100, fill_mode=CurrentClose())

        bars = make_bars(123, "cn")
        result = aq.run_backtest(
            data=ak_backtest._frame("SSE:600000", bars), strategy=SettlementProbe(),
            start_time=bars[120]["d"], end_time=bars[-1]["d"],
            **ak_backtest._engine_kwargs("cn", "SSE:600000", 10000, BacktestOptions()),
        )
        orders = result.orders_df
        self.assertTrue(((orders["side"] == "sell") & (orders["status"] == "rejected")).any())
        fills = result.executions_df
        bought = fills.loc[fills["side"] == "buy", "timestamp"].iloc[0]
        sold = fills.loc[fills["side"] == "sell", "timestamp"].iloc[0]
        self.assertGreater(ak_backtest._trade_day(sold, "cn"), ak_backtest._trade_day(bought, "cn"))
        self.assertEqual(fills["quantity"].tolist(), [100, 100])
        self.assertEqual(ak_backtest._engine_kwargs("cn", "SSE:512480", 10000, BacktestOptions())["stamp_tax_rate"], 0)


if __name__ == "__main__":
    unittest.main()
