from copy import deepcopy
from datetime import datetime, timezone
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
from app.models.entities import Portfolio, Trade
from app.schemas.portfolio import IndicatorHistory
from app.services import indicator_monitor
from app.services.indicator_trades import _trade_date, attach_trade_history


class IndicatorTradeHistoryTest(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.db.add_all([Portfolio(id=1, name="Default"), Portfolio(id=2, name="Other")])
        self.db.commit()
        api = FastAPI()
        api.add_middleware(MarketScopeMiddleware)
        api.include_router(portfolio.router)
        api.dependency_overrides[get_db] = lambda: self.db
        self.client = TestClient(api)

    def tearDown(self):
        self.client.close()
        self.db.close()
        self.engine.dispose()

    def _trade(self, day, side="Buy", quantity="10", price="10", *, symbol="SSE:600000", portfolio_id=1, commission="0", notes=None):
        trade = Trade(
            portfolio_id=portfolio_id,
            symbol=symbol,
            side=side,
            qty=Decimal(quantity),
            fill_price=Decimal(price),
            commission=Decimal(commission),
            closing_time=datetime.fromisoformat(day if "T" in day else f"{day}T23:00:00"),
            notes=notes,
        )
        self.db.add(trade)
        self.db.flush()
        return trade

    def _history(self, *days, symbol="SSE:600000"):
        return {
            "symbol": symbol,
            "ticker": symbol.split(":")[-1],
            "points": [{"date": day, "close": 11, "advice": [{"side": "B", "reason": "规则信号"}]} for day in days],
        }

    def _attach(self, payload):
        return attach_trade_history(self.db, 1, payload)

    def test_empty_history_does_not_query_or_modify_cache(self):
        payload = self._history()
        with patch.object(self.db, "query") as query:
            enriched = self._attach(payload)
        query.assert_not_called()
        self.assertEqual(enriched, payload)
        self.assertIsNot(enriched, payload)

    def test_buy_cost_carries_from_before_page_and_future_trades_are_excluded(self):
        self._trade("2026-10-30", quantity="100", price="10")
        self._trade("2026-11-04", quantity="100", price="20")
        enriched = self._attach(self._history("2026-11-02", "2026-11-03"))
        for point in enriched["points"]:
            self.assertEqual(point["position_qty"], 100)
            self.assertEqual(point["position_avg_cost"], 10)
            self.assertEqual(point["trades"], [])

    def test_same_day_records_keep_order_price_quantity_fee_and_notes(self):
        first = self._trade("2026-11-02T10:00:00", quantity="10", price="10", commission="3", notes="<script>alert(1)</script>")
        second = self._trade("2026-11-02T10:00:00", quantity="30", price="14")
        point = self._attach(self._history("2026-11-02"))["points"][0]
        self.assertEqual(point["position_qty"], 40)
        self.assertEqual(point["position_avg_cost"], 13)
        self.assertEqual([trade["id"] for trade in point["trades"]], [first.id, second.id])
        self.assertEqual(point["trades"][0]["fill_price"], 10)
        self.assertEqual(point["trades"][0]["qty"], 10)
        self.assertEqual(point["trades"][0]["commission"], 3)
        self.assertEqual(point["trades"][0]["notes"], first.notes)
        self.assertEqual(point["trades"][0]["closing_time"], first.closing_time)

    def test_partial_sale_loss_raises_break_even_cost_and_fees_stay_separate(self):
        self._trade("2026-11-02", quantity="100", price="10", commission="5")
        self._trade("2026-11-03", side="Sell", quantity="40", price="8", commission="2")
        points = self._attach(self._history("2026-11-02", "2026-11-03"))["points"]
        self.assertEqual(points[0]["position_avg_cost"], 10)
        self.assertEqual(points[1]["position_qty"], 60)
        self.assertAlmostEqual(points[1]["position_avg_cost"], 680 / 60)
        self.assertEqual(points[1]["trades"][0]["side"], "Sell")

    def test_cost_can_be_zero_or_negative_after_principal_is_recovered(self):
        self._trade("2026-11-02", quantity="3", price="10")
        self._trade("2026-11-03", side="Sell", quantity="1", price="30")
        self._trade("2026-11-04", side="Sell", quantity="1", price="15")
        points = self._attach(self._history("2026-11-02", "2026-11-03", "2026-11-04"))["points"]
        self.assertEqual(points[1]["position_avg_cost"], 0)
        self.assertEqual(points[2]["position_avg_cost"], -15)

    def test_full_exit_breaks_cost_line_and_reentry_starts_a_new_cycle(self):
        self._trade("2026-11-02", quantity="10", price="10")
        self._trade("2026-11-03", side="Sell", quantity="10", price="8")
        self._trade("2026-11-05", quantity="5", price="12")
        points = self._attach(self._history("2026-11-02", "2026-11-03", "2026-11-04", "2026-11-05"))["points"]
        self.assertEqual(points[0]["position_avg_cost"], 10)
        for point in points[1:3]:
            self.assertIsNone(point["position_avg_cost"])
            self.assertEqual(point["position_qty"], 0)
        self.assertEqual(points[1]["trades"][0]["side"], "Sell")
        self.assertEqual(points[3]["position_avg_cost"], 12)
        self.assertEqual(points[3]["position_qty"], 5)

    def test_same_day_exit_and_reentry_obey_transaction_id_order(self):
        self._trade("2026-11-02", quantity="10", price="10")
        sell = self._trade("2026-11-03T10:00:00", side="Sell", quantity="10", price="8")
        buy = self._trade("2026-11-03T10:00:00", quantity="4", price="15")
        point = self._attach(self._history("2026-11-03"))["points"][0]
        self.assertEqual(point["position_avg_cost"], 15)
        self.assertEqual(point["position_qty"], 4)
        self.assertEqual([trade["id"] for trade in point["trades"]], [sell.id, buy.id])

    def test_dividend_is_a_record_and_reduces_current_cycle_cost(self):
        self._trade("2026-11-02", quantity="10", price="10")
        self._trade("2026-11-03", side="Dividend", quantity="0", price="5")
        point = self._attach(self._history("2026-11-03"))["points"][0]
        self.assertEqual(point["position_avg_cost"], 9.5)
        self.assertEqual(point["trades"][0]["side"], "Dividend")

    def test_portfolio_symbol_and_case_are_scoped(self):
        self._trade("2026-11-02", symbol="sse:600000", quantity="7", price="9")
        self._trade("2026-11-02", symbol="SSE:600001", quantity="50", price="15")
        self._trade("2026-11-02", portfolio_id=2, quantity="100", price="50")
        point = self._attach(self._history("2026-11-02"))["points"][0]
        self.assertEqual(point["position_qty"], 7)
        self.assertEqual(point["position_avg_cost"], 9)
        self.assertEqual(len(point["trades"]), 1)

    def test_us_trade_after_china_midnight_uses_us_session_date(self):
        trade = self._trade("2026-11-04T01:00:00", symbol="NASDAQ:TEST", quantity="2", price="20")
        points = self._attach(self._history("2026-11-03", "2026-11-04", symbol="NASDAQ:TEST"))["points"]
        self.assertEqual([record["id"] for record in points[0]["trades"]], [trade.id])
        self.assertEqual(points[1]["trades"], [])
        self.assertEqual(points[1]["position_avg_cost"], 20)

    def test_cn_and_hk_trades_keep_local_calendar_date(self):
        for symbol in ("SSE:600000", "HKEX:03121"):
            with self.subTest(symbol=symbol):
                trade = self._trade("2026-11-04T01:00:00", symbol=symbol)
                points = self._attach(self._history("2026-11-03", "2026-11-04", symbol=symbol))["points"]
                self.assertEqual(points[0]["trades"], [])
                self.assertIsNone(points[0]["position_avg_cost"])
                self.assertEqual([record["id"] for record in points[1]["trades"]], [trade.id])
        timestamp = datetime(2026, 11, 3, 17, tzinfo=timezone.utc)
        self.assertEqual(_trade_date("SSE:600000", timestamp).isoformat(), "2026-11-04")
        self.assertEqual(_trade_date("HKEX:03121", timestamp).isoformat(), "2026-11-04")

    def test_paginated_cost_matches_full_history_and_signals_are_unchanged(self):
        self._trade("2026-10-30", quantity="10", price="10")
        self._trade("2026-11-02", quantity="10", price="12")
        self._trade("2026-11-03", side="Sell", quantity="5", price="9")
        full = self._attach(self._history("2026-10-30", "2026-11-02", "2026-11-03", "2026-11-04"))
        newest = self._attach(self._history("2026-11-03", "2026-11-04"))
        older = self._attach(self._history("2026-10-30", "2026-11-02"))
        self.assertEqual(full["points"], older["points"] + newest["points"])
        for point in full["points"]:
            self.assertEqual(point["advice"], [{"side": "B", "reason": "规则信号"}])

    def test_only_one_local_query_and_cached_payload_is_not_mutated(self):
        self._trade("2026-11-02", notes="test")
        payload = self._history("2026-11-02", "2026-11-03")
        saved = deepcopy(payload)
        statements = []

        def capture_query(connection, cursor, statement, parameters, context, executemany):
            statements.append(statement)

        event.listen(self.engine, "before_cursor_execute", capture_query)
        enriched = self._attach(payload)
        event.remove(self.engine, "before_cursor_execute", capture_query)
        self.assertEqual(len(statements), 1)
        self.assertEqual(payload, saved)
        public = IndicatorHistory(**enriched).model_dump(mode="json")
        self.assertEqual(public["points"][0]["position_avg_cost"], 10)
        self.assertEqual(public["points"][0]["trades"][0]["closing_time"], "2026-11-02T23:00:00")

    def test_cached_api_refreshes_trade_overlay_without_rebuilding_indicators(self):
        self._trade("2026-11-02", quantity="20", price="10")
        payload = self._history("2026-11-02", "2026-11-03")
        saved = deepcopy(payload)
        with (
            patch.object(indicator_monitor, "cached_indicator_history", return_value=payload) as cache,
            patch.object(portfolio, "build_indicator_history") as history,
        ):
            first = self.client.get("/api/holdings/indicator-history", params={"symbol": "SSE:600000", "market": "cn"})
            self._trade("2026-11-03", side="Sell", quantity="5", price="12")
            second = self.client.get("/api/holdings/indicator-history", params={"symbol": "SSE:600000", "market": "cn"})
        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(first.json()["points"][-1]["position_qty"], 20)
        self.assertEqual(second.json()["points"][-1]["position_qty"], 15)
        self.assertAlmostEqual(second.json()["points"][-1]["position_avg_cost"], 140 / 15)
        self.assertEqual(second.json()["points"][-1]["trades"][0]["side"], "Sell")
        self.assertEqual(cache.call_count, 2)
        history.assert_not_called()
        self.assertEqual(payload, saved)

    def test_closed_and_old_page_api_preserve_trade_fields(self):
        self._trade("2026-11-02", quantity="10", price="10")
        sale = self._trade("2026-11-03", side="Sell", quantity="10", price="12")
        payload = self._history("2026-11-02", "2026-11-03")
        with patch.object(portfolio, "build_indicator_history", return_value=payload):
            for params in ({}, {"before": "2026-11-04", "limit": 20}):
                with self.subTest(params=params):
                    response = self.client.get("/api/holdings/indicator-history", params={"symbol": "SSE:600000", "market": "cn", **params})
                    self.assertEqual(response.status_code, 200)
                    point = response.json()["points"][-1]
                    self.assertIsNone(point["position_avg_cost"])
                    self.assertEqual(point["position_qty"], 0)
                    self.assertEqual(point["trades"][0]["id"], sale.id)


if __name__ == "__main__":
    unittest.main()
