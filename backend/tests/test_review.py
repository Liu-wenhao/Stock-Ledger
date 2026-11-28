from collections import Counter
from datetime import date, datetime, time, timedelta
from decimal import Decimal
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api import portfolio
from app.core.database import Base, get_db
from app.main import MarketScopeMiddleware
from app.models.entities import DailyBar, MarketBar, MarketSymbol, Portfolio, PositionStop, PriceCache, SymbolMeta, Trade
from app.services import ledger, market, price_history, review, signals
from app.services.bars import bar_key
from app.services.market_bars import store_key
from app.services.market_scope import apply_market, clear_market, market_of
from app.services.symbols import to_market_symbol


class ReviewTest(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.db.add_all([Portfolio(id=1, name="Default"), Portfolio(id=2, name="Other")])
        self.today = date(2026, 11, 20)
        self.symbols = ["NASDAQ:INTC", "NASDAQ:MSFT", "NYSE:SPY", "SSE:601012", "SSE:512480", "HKEX:00005"]
        self.histories = {}
        for symbol_index, symbol in enumerate(self.symbols):
            self._history(symbol, Decimal(10 + symbol_index * 10))
        self.db.add_all([
            self._trade("CASH", "Deposit", 0, 10000, date(2026, 9, 1)),
            self._trade("NASDAQ:INTC", "Buy", 10, 10, date(2026, 9, 10)),
            self._trade("NASDAQ:INTC", "Sell", 4, 12, date(2026, 10, 15)),
            self._trade("NASDAQ:INTC", "Buy", 2, 11, date(2026, 11, 5)),
            self._trade("NASDAQ:INTC", "Dividend", 0, 1, date(2026, 10, 2), commission=0),
            self._trade("NASDAQ:MSFT", "Buy", 5, 20, date(2026, 9, 10)),
            self._trade("NASDAQ:MSFT", "Sell", 5, 22, date(2026, 10, 8)),
            self._trade("NASDAQ:MSFT", "Buy", 3, 20, date(2026, 11, 3)),
            self._trade("NASDAQ:MSFT", "Sell", 3, 18, date(2026, 11, 3), minute=1),
            self._trade("NYSE:SPY", "Buy", 2, 30, date(2026, 10, 5)),
            self._trade("CASH", "Withdrawal", 0, 10, date(2026, 11, 1)),
            self._trade("SSE:601012", "Buy", 100, 40, date(2026, 9, 10)),
            self._trade("SSE:512480", "Buy", 100, 50, date(2026, 9, 10)),
            self._trade("HKEX:00005", "Buy", 100, 60, date(2026, 9, 10)),
            self._trade("NASDAQ:MSFT", "Buy", 1000, 20, date(2026, 10, 1), portfolio_id=2),
        ])
        self.db.commit()
        for target in (
            "app.services.ledger.us_equity_session_date", "app.services.review.us_equity_session_date",
            "app.services.bars.frozen_through", "app.services.bars.cn_frozen", "app.services.bars.hk_frozen",
            "app.services.market_bars.last_session",
        ):
            replacement = patch(target, return_value=self.today)
            replacement.start()
            self.addCleanup(replacement.stop)
        for target in (
            "app.services.ledger.get_history_closes", "app.services.market.get_history_closes",
            "app.services.data_sources.fetch_daily_bars", "app.services.market._start_background_refresh",
        ):
            replacement = patch(target, side_effect=AssertionError("unexpected remote market-data request"))
            replacement.start()
            self.addCleanup(replacement.stop)
        token = apply_market("us")
        self.addCleanup(clear_market, token)
        self.counts = Counter()
        event.listen(self.engine, "before_cursor_execute", self._count_queries)

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def _count_queries(self, connection, cursor, statement, parameters, context, executemany):
        self.counts["sql"] += 1
        if "FROM trade" in statement:
            self.counts["trades"] += 1

    def _trade(self, symbol, side, quantity, price, day, commission=1, minute=0, portfolio_id=1):
        return Trade(
            portfolio_id=portfolio_id, symbol=symbol, side=side, qty=Decimal(quantity),
            fill_price=Decimal(price), commission=Decimal(commission),
            closing_time=datetime.combine(day, time(23, minute)),
        )

    def _history(self, symbol, base):
        self.histories[symbol] = {}
        stock = None
        if price_history.uses_market_store(symbol):
            stock = MarketSymbol(market=market_of(symbol), symbol=store_key(market_of(symbol), symbol))
            self.db.add(stock)
            self.db.flush()
        for offset in range(101):
            day = date(2026, 8, 12) + timedelta(days=offset)
            if day.weekday() >= 5:
                continue
            close = base + Decimal(offset) / 100
            self.histories[symbol][day.isoformat()] = close
            values = dict(bar_date=day, open=close, high=close + 2, low=close - 1, close=close, volume=1000000)
            if stock is not None:
                self.db.add(MarketBar(symbol_id=stock.id, **values))
                values = {**values, "close": Decimal("300"), "high": Decimal("301"), "low": base - 1}
            self.db.add(DailyBar(symbol=bar_key(symbol), **values))
        self.db.add(SymbolMeta(symbol=symbol, yahoo_symbol=to_market_symbol(symbol), name=symbol, currency={"cn": "CNY", "hk": "HKD"}.get(market_of(symbol), "USD")))
        self.db.add(PriceCache(symbol=symbol, price=self.histories[symbol][self.today.isoformat()] + 1, fetched_at=datetime.utcnow()))

    def _holding_stops(self, portfolio_id=1, include_closed=False):
        holdings = ledger.compute_holdings(self.db, portfolio_id, include_closed=include_closed)
        rows = review.enrich_holding_stop_levels(self.db, holdings["items"])
        return {row["symbol"]: row for row in rows}

    def _set_quote(self, symbol, price):
        quote = self.db.query(PriceCache).filter(PriceCache.symbol == symbol).one()
        quote.price = Decimal(price)
        quote.fetched_at = datetime.utcnow()
        self.db.commit()

    def test_holdings_stops_match_strategy_in_each_market_without_fetching(self):
        for market_name in ("us", "cn", "hk"):
            with self.subTest(market=market_name):
                token = apply_market(market_name)
                try:
                    with (
                        patch.object(signals, "_load_bars", wraps=signals._load_bars) as loader,
                        patch("app.services.bars.load_symbol_bars", side_effect=AssertionError("holdings fetched external daily bars")),
                    ):
                        holdings = self._holding_stops()
                        strategy = review.build_strategy(self.db, start=date(2026, 9, 1), end=self.today, section="positions")
                    self.assertEqual(set(holdings), {row["symbol"] for row in strategy["open_positions"]})
                    for position in strategy["open_positions"]:
                        row = holdings[position["symbol"]]
                        self.assertEqual(row["suggested_stop_price"], position["trailing_stop_price"])
                        self.assertEqual(row["mandatory_stop_price"], position["hard_stop_price"])
                    for call in loader.call_args_list:
                        self.assertTrue(call.kwargs["full_market"])
                        self.assertFalse(call.kwargs["fetch_missing"])
                        self.assertIs(call.kwargs["db"], self.db)
                finally:
                    clear_market(token)

    def test_quote_changes_update_suggested_stop_without_reanchoring_initial_risk(self):
        symbol = "NASDAQ:INTC"
        self._set_quote(symbol, "30")
        first = self._holding_stops()[symbol]
        self.assertEqual(first["suggested_stop_price"], Decimal("23.40"))
        self._set_quote(symbol, "31")
        updated = self._holding_stops()[symbol]
        self.assertEqual(updated["suggested_stop_price"], Decimal("24.40"))
        self.assertEqual(updated["mandatory_stop_price"], first["mandatory_stop_price"])
        strategy = review.build_strategy(self.db, section="positions")
        position = next(row for row in strategy["open_positions"] if row["symbol"] == symbol)
        self.assertEqual(updated["suggested_stop_price"], position["trailing_stop_price"])

    def test_completed_daily_atr_changes_are_visible_on_the_next_request(self):
        symbol = "NASDAQ:INTC"
        self._set_quote(symbol, "30")
        first = self._holding_stops()[symbol]
        stock = self.db.query(MarketSymbol).filter(MarketSymbol.symbol == "INTC").one()
        bar = self.db.query(MarketBar).filter(MarketBar.symbol_id == stock.id, MarketBar.bar_date == self.today).one()
        bar.high += Decimal("5")
        self.db.commit()
        updated = self._holding_stops()[symbol]
        self.assertNotEqual(updated["suggested_stop_price"], first["suggested_stop_price"])
        self.assertEqual(updated["mandatory_stop_price"], first["mandatory_stop_price"])
        strategy = review.build_strategy(self.db, section="positions")
        position = next(row for row in strategy["open_positions"] if row["symbol"] == symbol)
        self.assertEqual(updated["suggested_stop_price"], position["trailing_stop_price"])

    def test_entry_day_history_correction_recalculates_mandatory_stop(self):
        symbol = "NASDAQ:INTC"
        first = self._holding_stops()[symbol]
        stock = self.db.query(MarketSymbol).filter(MarketSymbol.symbol == "INTC").one()
        bars = self.db.query(MarketBar).filter(MarketBar.symbol_id == stock.id, MarketBar.bar_date <= date(2026, 9, 10)).all()
        for bar in bars:
            bar.high += Decimal("1")
        self.db.commit()
        updated = self._holding_stops()[symbol]
        self.assertEqual(first["mandatory_stop_price"], Decimal("4.25"))
        self.assertEqual(updated["mandatory_stop_price"], Decimal("2.25"))
        strategy = review.build_strategy(self.db, section="positions")
        position = next(row for row in strategy["open_positions"] if row["symbol"] == symbol)
        self.assertEqual(updated["mandatory_stop_price"], position["hard_stop_price"])

    def test_add_sell_close_and_reentry_recalculate_only_the_current_cycle(self):
        symbol = "NASDAQ:INTC"
        self._set_quote(symbol, "30")
        first = self._holding_stops()[symbol]
        self.db.add(self._trade(symbol, "Buy", 8, 20, self.today))
        self.db.commit()
        added = self._holding_stops()[symbol]
        self.assertGreater(added["mandatory_stop_price"], first["mandatory_stop_price"])
        self.db.add(self._trade(symbol, "Sell", 4, 25, self.today, minute=1))
        self.db.commit()
        trimmed = self._holding_stops()[symbol]
        self.assertEqual(trimmed["mandatory_stop_price"], added["mandatory_stop_price"])
        self.assertNotEqual(trimmed["avg_price"], trimmed["lot_avg_price"])
        self.db.add(self._trade(symbol, "Sell", 12, 30, self.today, minute=2))
        self.db.commit()
        closed = self._holding_stops(include_closed=True)[symbol]
        self.assertIsNone(closed["suggested_stop_price"])
        self.assertIsNone(closed["mandatory_stop_price"])
        self.db.add(self._trade(symbol, "Buy", 2, 40, self.today, minute=3))
        self.db.commit()
        self._set_quote(symbol, "41")
        reopened = self._holding_stops()[symbol]
        self.assertEqual(reopened["mandatory_stop_price"], Decimal("34.00"))
        self.assertIsNone(reopened["suggested_stop_price"])
        strategy = review.build_strategy(self.db, section="positions")
        position = next(row for row in strategy["open_positions"] if row["symbol"] == symbol)
        self.assertEqual(reopened["mandatory_stop_price"], position["hard_stop_price"])

    def test_stale_history_clears_automatic_values_and_backfill_restores_them(self):
        symbol = "NYSE:SPY"
        self._set_quote(symbol, "50")
        rows = [self._holding_stops()[symbol]]
        rows[0]["stop_price"] = Decimal("25")
        self.assertIsNotNone(rows[0]["suggested_stop_price"])
        self.db.query(DailyBar).filter(DailyBar.symbol == bar_key(symbol), DailyBar.bar_date == self.today).delete()
        self.db.commit()
        review.enrich_holding_stop_levels(self.db, rows)
        self.assertIsNone(rows[0]["suggested_stop_price"])
        self.assertIsNone(rows[0]["mandatory_stop_price"])
        self.assertEqual(rows[0]["stop_price"], Decimal("25"))
        close = self.histories[symbol][self.today.isoformat()]
        self.db.add(DailyBar(symbol=bar_key(symbol), bar_date=self.today, open=close, high=close + 2, low=close - 1, close=close, volume=1000000))
        self.db.commit()
        review.enrich_holding_stop_levels(self.db, rows)
        self.assertIsNotNone(rows[0]["suggested_stop_price"])
        self.assertIsNotNone(rows[0]["mandatory_stop_price"])
        self.assertEqual(rows[0]["stop_price"], Decimal("25"))

    def test_missing_stock_market_history_never_uses_legacy_daily_stops(self):
        symbol = "NASDAQ:INTC"
        stock = self.db.query(MarketSymbol).filter(MarketSymbol.symbol == "INTC").one()
        self.db.query(MarketBar).filter(MarketBar.symbol_id == stock.id).delete()
        self.db.commit()
        row = self._holding_stops()[symbol]
        self.assertIsNone(row["suggested_stop_price"])
        self.assertIsNone(row["mandatory_stop_price"])

    def test_unfinished_daily_bar_does_not_change_stops(self):
        symbol = "NASDAQ:INTC"
        self._set_quote(symbol, "30")
        first = self._holding_stops()[symbol]
        stock = self.db.query(MarketSymbol).filter(MarketSymbol.symbol == "INTC").one()
        self.db.add(MarketBar(symbol_id=stock.id, bar_date=date(2026, 11, 23), open=100, high=110, low=90, close=100, volume=1000000))
        self.db.commit()
        updated = self._holding_stops()[symbol]
        self.assertEqual(updated["suggested_stop_price"], first["suggested_stop_price"])
        self.assertEqual(updated["mandatory_stop_price"], first["mandatory_stop_price"])

    def test_cn_stop_high_water_uses_cn_completed_day_not_us_cutoff(self):
        token = apply_market("cn")
        try:
            symbol = "SSE:601012"
            stock = self.db.query(MarketSymbol).filter(MarketSymbol.symbol == store_key("cn", symbol)).one()
            completed = date(2026, 11, 23)
            self.db.add(MarketBar(symbol_id=stock.id, bar_date=completed, open=70, high=71, low=69, close=70, volume=1000000))
            self.db.commit()
            with patch("app.services.market_bars.last_session", side_effect=lambda market_name: completed if market_name == "cn" else self.today):
                row = self._holding_stops()[symbol]
                strategy = review.build_strategy(self.db, end=self.today, section="positions")
            position = next(item for item in strategy["open_positions"] if item["symbol"] == symbol)
            self.assertIsNotNone(row["suggested_stop_price"])
            self.assertEqual(position["high_water_price"], Decimal("70.00"))
            self.assertEqual(row["suggested_stop_price"], position["trailing_stop_price"])
            self.assertEqual(row["mandatory_stop_price"], position["hard_stop_price"])
        finally:
            clear_market(token)

    def test_closed_watch_and_invalid_cost_rows_clear_old_automatic_stops(self):
        rows = [
            {"symbol": "NASDAQ:INTC", "quantity": 0, "suggested_stop_price": 10, "mandatory_stop_price": 9, "stop_price": 8},
            {"symbol": "NYSE:SPY", "quantity": 0, "closed": True, "suggested_stop_price": 10, "mandatory_stop_price": 9},
        ]
        with patch.object(review, "_load_strategy_bars", side_effect=AssertionError("flat rows loaded strategy bars")):
            review.enrich_holding_stop_levels(self.db, rows)
        self.assertTrue(all(row["suggested_stop_price"] is None and row["mandatory_stop_price"] is None for row in rows))
        self.assertEqual(rows[0]["stop_price"], 8)
        invalid = {"symbol": "NASDAQ:INTC", "quantity": 1, "lot_avg_price": 0, "avg_price": 0, "suggested_stop_price": 10, "mandatory_stop_price": 9}
        review.enrich_holding_stop_levels(self.db, [invalid])
        self.assertIsNone(invalid["suggested_stop_price"])
        self.assertIsNone(invalid["mandatory_stop_price"])

    def test_automatic_stops_remain_portfolio_scoped_and_preserve_custom_stops(self):
        first = self._holding_stops()
        second = self._holding_stops(portfolio_id=2)
        self.assertEqual(set(first), {"NASDAQ:INTC", "NYSE:SPY"})
        self.assertEqual(set(second), {"NASDAQ:MSFT"})
        self.db.add(PositionStop(portfolio_id=1, symbol="NASDAQ:INTC", stop_price=9, stop_qty=3))
        self.db.commit()
        result = portfolio.holdings(view="positions", watch=False, db=self.db)
        row = next(item for item in result.items if item.symbol == "NASDAQ:INTC")
        self.assertEqual(row.stop_price, Decimal("9"))
        self.assertEqual(row.stop_qty, Decimal("3"))
        self.assertEqual(row.mandatory_stop_price, first[row.symbol]["mandatory_stop_price"])
        self.assertEqual(self.db.query(PositionStop).one().stop_price, Decimal("9"))

    def test_period_batches_match_independent_replay_and_pnl_formula(self):
        periods = review._month_slices(date(2026, 9, 1), self.today)
        periods += [(date(2026, 9, 1), self.today), (self.today, date(2026, 9, 1))]
        trades = ledger.load_trades(self.db)
        self.counts.clear()
        results = ledger.period_holdings_many(self.db, periods, trades=trades)
        self.assertEqual(self.counts["trades"], 0)
        query_count = self.counts["sql"]
        for (start, end), result in zip(periods, results):
            if start > end:
                start, end = end, start
            left = start
            while left.weekday() >= 5:
                left += timedelta(days=1)
            right = min(end, self.today)
            while right.weekday() >= 5:
                right -= timedelta(days=1)
            prior = ledger.previous_us_session_date(left)
            opening = ledger.replay_until_session(trades, prior)
            closing = ledger.replay_until_session(trades, right)
            expected_total = Decimal("0")
            for row in result["items"]:
                symbol = row["symbol"]
                opening_qty = opening.positions.get(symbol, ledger.PositionState()).quantity
                closing_qty = closing.positions.get(symbol, ledger.PositionState()).quantity
                self.assertEqual(row["opening_quantity"], opening_qty)
                self.assertEqual(row["quantity"], closing_qty)
                symbol_trades = [trade for trade in trades if trade.symbol == symbol and trade.side in {"Buy", "Sell"} and left <= ledger.trade_us_session_date(trade.closing_time) <= right]
                buys = sum((trade.qty * trade.fill_price for trade in symbol_trades if trade.side == "Buy"), Decimal("0"))
                sells = sum((trade.qty * trade.fill_price for trade in symbol_trades if trade.side == "Sell"), Decimal("0"))
                fees = sum((trade.commission for trade in symbol_trades), Decimal("0"))
                closes = {day: value for day, value in self.histories[symbol].items() if (prior - timedelta(days=14)).isoformat() <= day <= right.isoformat()}
                previous = ledger._close_on_or_before(closes, prior)
                last = ledger._close_on_or_before(closes, right)
                if right == self.today:
                    last = self.histories[symbol][self.today.isoformat()] + 1
                expected = closing_qty * last - opening_qty * previous - buys + sells - fees
                self.assertEqual(row["day_pnl"], expected.quantize(Decimal("0.01")))
                expected_total += expected
            self.assertEqual(result["total_pnl"], expected_total.quantize(Decimal("0.01")))
        self.assertLessEqual(query_count, 5)
        self.assertEqual(results[-1], results[-2])

    def test_five_year_review_reads_trades_and_history_once(self):
        with patch.object(ledger, "load_history_closes", wraps=price_history.load_history_closes) as history:
            payload = review.build_review(self.db, start=date(2021, 11, 20), end=self.today)
        self.assertEqual(len(payload["monthly"]), 61)
        self.assertEqual(self.counts["trades"], 1)
        history.assert_called_once()
        self.assertEqual(payload["behavior"]["closed_cycles"], 2)
        self.assertEqual(payload["behavior"]["wins"], 1)
        self.assertEqual(payload["behavior"]["losses"], 1)
        self.assertEqual(payload["behavior"]["t_trades"], 1)
        self.assertEqual({row["symbol"] for row in payload["open_positions"]}, {"NASDAQ:INTC", "NYSE:SPY"})
        self.assertLessEqual(self.counts["sql"], 6)

    def test_strategy_uses_one_trade_read_and_full_market_bars_with_shared_session(self):
        with (
            patch.object(signals, "_load_bars", wraps=signals._load_bars) as loader,
            patch.object(ledger, "compute_summary", side_effect=AssertionError("unnecessary portfolio recomputation")),
        ):
            result = review.build_strategy(self.db, start=date(2026, 9, 1), end=self.today)
        self.assertEqual(self.counts["trades"], 1)
        self.assertEqual(loader.call_count, 3)
        for call in loader.call_args_list:
            self.assertTrue(call.kwargs["full_market"])
            self.assertFalse(call.kwargs["fetch_missing"])
            self.assertIs(call.kwargs["db"], self.db)
        expected_cash = ledger.replay(ledger.load_trades(self.db)).cash.quantize(Decimal("0.01"))
        self.assertEqual(result["allocation"]["cash"], expected_cash)
        position = next(row for row in result["open_positions"] if row["symbol"] == "NASDAQ:INTC")
        self.assertEqual(position["hard_stop_price"], Decimal("4.25"))
        self.assertEqual({row["symbol"] for row in result["reentry_candidates"]}, {"NASDAQ:MSFT"})

    def test_sections_only_compute_requested_plans(self):
        with patch.object(signals, "_load_bars", wraps=signals._load_bars) as loader:
            positions = review.build_strategy(self.db, start=date(2026, 9, 1), end=self.today, section="positions")
            self.assertEqual({call.args[0] for call in loader.call_args_list}, {"NASDAQ:INTC", "NYSE:SPY"})
            self.assertEqual(positions["reentry_candidates"], [])
            loader.reset_mock()
            reentry = review.build_strategy(self.db, start=date(2026, 9, 1), end=self.today, section="reentry")
            self.assertEqual({call.args[0] for call in loader.call_args_list}, {"NASDAQ:MSFT"})
            self.assertEqual(len(reentry["reentry_candidates"]), 1)

    def test_market_and_portfolio_are_not_mixed_or_cached(self):
        first = review.build_review(self.db, start=date(2026, 9, 1), end=self.today)
        token = apply_market("cn")
        try:
            other_market = review.build_review(self.db, start=date(2026, 9, 1), end=self.today)
        finally:
            clear_market(token)
        other_portfolio = review.build_review(self.db, portfolio_id=2, start=date(2026, 9, 1), end=self.today)
        self.assertEqual({row["symbol"] for row in other_market["open_positions"]}, {"SSE:601012", "SSE:512480"})
        self.assertEqual({row["symbol"] for row in other_portfolio["open_positions"]}, {"NASDAQ:MSFT"})
        self.db.add(self._trade("NASDAQ:INTC", "Sell", 8, 15, self.today))
        self.db.commit()
        updated = review.build_review(self.db, start=date(2026, 9, 1), end=self.today)
        self.assertEqual(len(first["open_positions"]), 2)
        self.assertEqual({row["symbol"] for row in updated["open_positions"]}, {"NYSE:SPY"})

    def test_empty_weekend_and_future_periods_skip_all_data_reads(self):
        with patch.object(ledger, "load_trades", side_effect=AssertionError("empty interval read trades")):
            result = ledger.period_holdings_many(self.db, [(date(2026, 11, 21), date(2026, 11, 22)), (date(2026, 11, 25), date(2026, 11, 26))])
        self.assertTrue(all(row["items"] == [] for row in result))
        self.assertEqual(self.counts["sql"], 0)

    def test_batched_closes_keep_store_selection_and_completed_cutoffs(self):
        self.db.add(DailyBar(symbol=bar_key("NYSE:SPY"), bar_date=date(2026, 11, 23), close=999))
        self.db.commit()
        self.counts.clear()
        result = price_history.load_history_closes(self.db, [*self.symbols, "INTC"], date(2026, 11, 1), date(2026, 11, 23))
        self.assertEqual(result["NASDAQ:INTC"], result["INTC"])
        self.assertNotIn("2026-11-23", result["NYSE:SPY"])
        for symbol in self.symbols:
            self.assertEqual(result[symbol][self.today.isoformat()], self.histories[symbol][self.today.isoformat()])
            self.assertTrue(all(day >= "2026-11-01" for day in result[symbol]))
        self.assertEqual(self.counts["sql"], 3)

    def test_missing_stock_history_does_not_fetch_or_use_legacy_daily_closes(self):
        stock = self.db.query(MarketSymbol).filter(MarketSymbol.symbol == "INTC").one()
        self.db.query(MarketBar).filter(MarketBar.symbol_id == stock.id).delete()
        self.db.commit()
        result = price_history.load_history_closes(self.db, ["NASDAQ:INTC"], date(2026, 9, 1), self.today)
        self.assertEqual(result["NASDAQ:INTC"], {})
        period = ledger.period_holdings(self.db, date(2026, 10, 1), date(2026, 10, 31))
        row = next(row for row in period["items"] if row["symbol"] == "NASDAQ:INTC")
        self.assertIsNone(row["day_pnl"])
        self.assertFalse(row["pricing_complete"])

    def test_existing_quote_snapshots_take_two_queries_for_all_symbols(self):
        quotes = market.get_quotes(self.db, self.symbols)
        self.assertEqual(self.counts["sql"], 2)
        for symbol in self.symbols:
            self.assertEqual(quotes[symbol]["price"], self.histories[symbol][self.today.isoformat()] + 1)

    def test_missing_etf_close_never_blocks_on_a_provider_or_generates_stale_actions(self):
        self.db.query(DailyBar).filter(DailyBar.symbol == bar_key("NYSE:SPY"), DailyBar.bar_date == self.today).delete()
        self.db.commit()
        with patch("app.services.bars.load_symbol_bars", side_effect=AssertionError("strategy fetched missing ETF bars")) as daily:
            result = review.build_strategy(self.db, start=date(2026, 9, 1), end=self.today)
        daily.assert_not_called()
        position = next(row for row in result["open_positions"] if row["symbol"] == "NYSE:SPY")
        self.assertIsNone(position["hard_stop_price"])
        self.assertEqual(position["action"], "hold")
        self.assertIn("日线待补齐", position["action_label"])
        self.assertTrue(any("NYSE:SPY" in warning for warning in result["warnings"]))

    def test_stale_reentry_history_never_creates_a_ready_buy_signal(self):
        stock = self.db.query(MarketSymbol).filter(MarketSymbol.symbol == "MSFT").one()
        self.db.query(MarketBar).filter(MarketBar.symbol_id == stock.id, MarketBar.bar_date == self.today).delete()
        self.db.commit()
        result = review.build_strategy(self.db, start=date(2026, 9, 1), end=self.today, section="reentry")
        candidate = result["reentry_candidates"][0]
        self.assertEqual(candidate["status"], "unavailable")
        self.assertFalse(candidate["technical_ready"])
        self.assertEqual(candidate["technical_signal"], "")
        self.assertTrue(any("NASDAQ:MSFT" in warning for warning in result["warnings"]))

    def test_quote_batch_initializes_metadata_without_changing_refresh_behavior(self):
        self.db.add(PriceCache(symbol="NASDAQ:AAPL", price=100, fetched_at=datetime.utcnow()))
        self.db.commit()
        with patch("app.services.bars.session_closed", return_value=True):
            quotes = market.get_quotes(self.db, ["NASDAQ:AAPL", "SSE:601012", "HKEX:00005"])
        self.assertEqual(quotes["NASDAQ:AAPL"]["price"], Decimal("100"))
        self.assertEqual(self.db.query(SymbolMeta).filter(SymbolMeta.symbol == "NASDAQ:AAPL").one().name, "Apple Inc.")
        self.counts.clear()
        market.get_quotes(self.db, ["NASDAQ:AAPL", "SSE:601012", "HKEX:00005"])
        self.assertEqual(self.counts["sql"], 2)

    def test_disabled_quote_refresh_never_waits_for_missing_external_quotes(self):
        with (
            patch.object(market.settings, "market_refresh_enabled", False),
            patch.object(market, "_fetch_global_stock_data_batch", side_effect=AssertionError("disabled quote refresh fetched")) as fetch,
        ):
            quotes = market.get_quotes(self.db, ["NASDAQ:MISSING"])
        fetch.assert_not_called()
        self.assertIsNone(quotes["NASDAQ:MISSING"]["price"])


class ReviewApiTest(unittest.TestCase):
    def setUp(self):
        api = FastAPI()
        api.add_middleware(MarketScopeMiddleware)
        api.include_router(portfolio.router)
        self.db = object()
        api.dependency_overrides[get_db] = lambda: self.db
        self.client = TestClient(api)
        self.payload = {"meta": {}, "capital": {}, "behavior": {}}

    def tearDown(self):
        self.client.close()

    def test_strategy_section_defaults_and_scoped_query_are_forwarded(self):
        with patch.object(review, "build_strategy", return_value=self.payload) as builder:
            for section in ("strategy", "positions", "reentry"):
                params = {"start": "2026-10-01", "end": "2026-11-20"}
                if section != "strategy":
                    params["section"] = section
                response = self.client.get("/api/analysis/strategy", params=params)
                self.assertEqual(response.status_code, 200)
                builder.assert_called_with(self.db, start=date(2026, 10, 1), end=date(2026, 11, 20), section=section)

    def test_unknown_section_is_rejected_before_data_access(self):
        with patch.object(review, "build_strategy") as builder:
            self.assertEqual(self.client.get("/api/analysis/strategy?section=backtest").status_code, 422)
        builder.assert_not_called()

    def test_backtest_rule_catalog_never_reads_or_calculates_portfolio_data(self):
        with (
            patch.object(review, "build_strategy", side_effect=AssertionError("strategy calculated")),
            patch.object(review, "build_review", side_effect=AssertionError("review calculated")),
        ):
            response = self.client.get("/api/analysis/strategy/rules")
        self.assertEqual(response.status_code, 200)
        rules = response.json()
        self.assertEqual(len(rules), 4)
        self.assertTrue(all(row["id"] and row["core"] for row in rules))


if __name__ == "__main__":
    unittest.main()
