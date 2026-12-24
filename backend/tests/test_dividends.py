from datetime import date, datetime
from decimal import Decimal
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api import dividends
from app.core.database import Base, get_db
from app.main import MarketScopeMiddleware
from app.models.entities import Portfolio, Trade
from app.services.dividends import CorporateAction, book_dividends, eligible_quantity, pending_dividends
from app.services.ledger import PortfolioState, apply_trade, replay
from app.services.market_scope import apply_market, clear_market


class DividendRulesTest(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.db.add(Portfolio(id=1, name="Default"))
        self.db.commit()
        self.market_token = apply_market("cn")
        api = FastAPI()
        api.add_middleware(MarketScopeMiddleware)
        api.include_router(dividends.router)
        api.dependency_overrides[get_db] = lambda: self.db
        self.client = TestClient(api)

    def tearDown(self):
        clear_market(self.market_token)
        self.client.close()
        self.db.close()
        self.engine.dispose()

    def _trade(self, day, side="Buy", quantity="100", price="10", *, symbol="SSE:600362"):
        trade = Trade(
            portfolio_id=1,
            symbol=symbol,
            side=side,
            qty=Decimal(quantity),
            fill_price=Decimal(price),
            commission=Decimal("0"),
            closing_time=datetime.fromisoformat(f"{day}T23:00:00"),
        )
        self.db.add(trade)
        self.db.flush()
        return trade

    def _cn_cash(self, symbol="SSE:600362"):
        return [
            CorporateAction(
                symbol=symbol,
                kind="cash",
                ex_date=date(2026, 7, 17),
                entitlement_date=date(2026, 7, 16),
                pay_date=date(2026, 7, 17),
                per_share=Decimal("0.6"),
                source="test",
            )
        ]

    def test_cn_sale_on_record_date_has_no_right(self):
        self._trade("2026-07-01", quantity="800")
        self._trade("2026-07-16", side="Sell", quantity="800", price="12")
        trades = self.db.query(Trade).all()
        self.assertEqual(eligible_quantity(trades, "SSE:600362", date(2026, 7, 16)), Decimal("0"))

    def test_cn_hold_through_record_date_keeps_shares(self):
        self._trade("2026-07-01", quantity="800")
        self._trade("2026-07-17", side="Sell", quantity="800", price="12")
        trades = self.db.query(Trade).all()
        self.assertEqual(eligible_quantity(trades, "SSE:600362", date(2026, 7, 16)), Decimal("800"))

    def test_us_buy_on_ex_date_has_no_right(self):
        clear_market(self.market_token)
        self.market_token = apply_market("us")
        self._trade("2026-11-11", quantity="10", price="20", symbol="NASDAQ:AAPL")
        self._trade("2026-11-12", quantity="5", price="20", symbol="NASDAQ:AAPL")
        trades = self.db.query(Trade).all()
        # Ex-date 2026-11-12, entitlement is the previous session 2026-11-11.
        self.assertEqual(eligible_quantity(trades, "NASDAQ:AAPL", date(2026, 11, 11)), Decimal("10"))

    def test_cash_books_on_pay_date(self):
        self._trade("2026-07-01", quantity="800")
        items = pending_dividends(
            self.db,
            market="cn",
            today=date(2026, 7, 17),
            loader=lambda symbol: self._cn_cash(symbol),
        )
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["eligible_qty"], 800)
        self.assertEqual(items[0]["cash_amount"], 480)
        self.assertTrue(items[0]["bookable"])
        result = book_dividends(
            self.db,
            [{"key": items[0]["key"], "cash_amount": Decimal("470")}],
            market="cn",
            today=date(2026, 7, 17),
            loader=lambda symbol: self._cn_cash(symbol),
        )
        self.assertEqual(result["booked"], [items[0]["key"]])
        booked = self.db.query(Trade).filter(Trade.side == "Dividend").one()
        self.assertEqual(booked.closing_time.date(), date(2026, 7, 17))
        self.assertEqual(Decimal(booked.fill_price), Decimal("470"))
        state = replay(self.db.query(Trade).all())
        self.assertEqual(state.cash, Decimal("-8000") + Decimal("470"))

    def test_pay_date_in_future_is_listed_not_booked(self):
        self._trade("2026-07-01", quantity="800")
        items = pending_dividends(
            self.db,
            market="cn",
            today=date(2026, 7, 16),
            loader=lambda symbol: self._cn_cash(symbol),
        )
        self.assertEqual(items[0]["status"], "waiting")
        self.assertFalse(items[0]["bookable"])
        result = book_dividends(
            self.db,
            [{"key": items[0]["key"]}],
            market="cn",
            today=date(2026, 7, 16),
            loader=lambda symbol: self._cn_cash(symbol),
        )
        self.assertEqual(result["booked"], [])
        self.assertEqual(self.db.query(Trade).filter(Trade.side == "Dividend").count(), 0)

    def test_bonus_adds_shares_and_keeps_total_cost(self):
        buy = self._trade("2026-07-01", quantity="100", price="10")
        bonus = Trade(
            portfolio_id=1,
            symbol="SSE:600362",
            side="Bonus",
            qty=Decimal("20"),
            fill_price=Decimal("0"),
            commission=Decimal("0"),
            closing_time=datetime.fromisoformat("2026-07-17T23:00:00"),
        )
        state = PortfolioState()
        apply_trade(state, buy)
        before = state.positions["SSE:600362"].cost_basis
        cash_before = state.cash
        apply_trade(state, bonus)
        position = state.positions["SSE:600362"]
        self.assertEqual(position.quantity, Decimal("120"))
        self.assertEqual(position.cost_basis, before)
        self.assertEqual(position.avg_price, before / Decimal("120"))
        self.assertEqual(state.cash, cash_before)

    def test_repeat_confirm_does_not_write_second_row(self):
        self._trade("2026-07-01", quantity="800")
        loader = lambda symbol: self._cn_cash(symbol)
        items = pending_dividends(self.db, market="cn", today=date(2026, 7, 17), loader=loader)
        book_dividends(self.db, [{"key": items[0]["key"]}], market="cn", today=date(2026, 7, 17), loader=loader)
        again = pending_dividends(self.db, market="cn", today=date(2026, 7, 17), loader=loader)
        self.assertEqual(again[0]["status"], "booked")
        result = book_dividends(self.db, [{"key": items[0]["key"]}], market="cn", today=date(2026, 7, 17), loader=loader)
        self.assertEqual(result["booked"], [])
        self.assertEqual(self.db.query(Trade).filter(Trade.side == "Dividend").count(), 1)

    def test_source_failure_does_not_invent_amount(self):
        self._trade("2026-07-01", quantity="800")

        def broken(_symbol):
            raise RuntimeError("feed down")

        items = pending_dividends(self.db, market="cn", today=date(2026, 7, 17), loader=broken)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["status"], "unverified")
        self.assertIsNone(items[0]["cash_amount"])
        self.assertFalse(items[0]["bookable"])

    def test_manual_dividend_same_date_and_amount_is_already_booked(self):
        self._trade("2026-07-01", quantity="800")
        self.db.add(
            Trade(
                portfolio_id=1,
                symbol="SSE:600362",
                side="Dividend",
                qty=Decimal("0"),
                fill_price=Decimal("480"),
                commission=Decimal("0"),
                closing_time=datetime.fromisoformat("2026-07-17T23:00:00"),
            )
        )
        self.db.flush()
        items = pending_dividends(
            self.db,
            market="cn",
            today=date(2026, 7, 17),
            loader=lambda symbol: self._cn_cash(symbol),
        )
        self.assertEqual(items[0]["status"], "booked")

    def test_pending_api_uses_market_query(self):
        self._trade("2026-07-01", quantity="800")
        with patch("app.api.dividends.pending_dividends", return_value=[]) as pending:
            response = self.client.get("/api/dividends/pending?market=cn")
        self.assertEqual(response.status_code, 200)
        pending.assert_called_once()
        self.assertEqual(pending.call_args.kwargs["market"], "cn")


if __name__ == "__main__":
    unittest.main()
