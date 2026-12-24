"""CN/HK trade-only books: zero cash display and NAV from stored bar history."""

from datetime import date, datetime, time
from decimal import Decimal
import unittest
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.database import Base
from app.models.entities import DailyBar, Trade
from app.services import ledger
from app.services.market_scope import apply_market, clear_market


class HkBookCashNavTest(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.token = apply_market("hk")
        self.addCleanup(clear_market, self.token)
        self.addCleanup(self.engine.dispose)
        self.addCleanup(self.db.close)

    def _trade(self, symbol, side, qty, price, day, commission=1):
        return Trade(
            portfolio_id=1,
            symbol=symbol,
            side=side,
            qty=Decimal(qty),
            fill_price=Decimal(price),
            commission=Decimal(commission),
            closing_time=datetime.combine(day, time(23, 0)),
        )

    def test_hk_trade_only_book_reports_zero_cash(self):
        self.db.add_all(
            [
                self._trade("HKEX:03121", "Buy", 100, 5, date(2026, 11, 3)),
                self._trade("HKEX:03121", "Sell", 50, 6, date(2026, 11, 4)),
            ]
        )
        self.db.commit()
        with patch.object(ledger, "get_quotes", return_value={"HKEX:03121": {"price": 6.5, "prev_close": 6}}):
            summary = ledger.compute_summary(self.db)
            holdings = ledger.compute_holdings(self.db)
        self.assertEqual(summary["cash"], Decimal("0"))
        self.assertEqual(holdings["cash"], Decimal("0"))
        self.assertGreater(summary["holdings_value"], Decimal("0"))
        self.assertEqual(summary["portfolio_value"], summary["holdings_value"])

    def test_nav_series_marks_hk_with_stored_history_not_avg_cost(self):
        self.db.add(self._trade("HKEX:03121", "Buy", 100, 5, date(2026, 11, 3), commission=0))
        self.db.commit()
        history = {
            "HKEX:03121": {
                "2026-11-03": Decimal("5"),
                "2026-11-04": Decimal("6"),
                "2026-11-05": Decimal("7"),
            }
        }
        with (
            patch.object(ledger, "us_equity_session_date", return_value=date(2026, 11, 5)),
            patch.object(ledger, "trade_us_session_date", side_effect=lambda dt: dt.date()),
            patch.object(ledger, "load_history_closes", return_value=history) as loader,
            patch.object(ledger, "get_history_closes", side_effect=AssertionError("Sina history must not mark HK NAV")),
        ):
            rows = ledger.build_nav_series(self.db, rebuild=True)
        loader.assert_called()
        by_date = {row.nav_date: row for row in rows}
        self.assertEqual(by_date[date(2026, 11, 3)].holdings_value, Decimal("500"))
        self.assertEqual(by_date[date(2026, 11, 4)].holdings_value, Decimal("600"))
        self.assertEqual(by_date[date(2026, 11, 5)].holdings_value, Decimal("700"))
        self.assertEqual(by_date[date(2026, 11, 3)].cash, Decimal("0"))
        cal = ledger._build_daily_pnl_items(rows)
        moves = {item["date"]: item["pnl"] for item in cal}
        self.assertEqual(moves[date(2026, 11, 4)], Decimal("100.00"))
        self.assertEqual(moves[date(2026, 11, 5)], Decimal("100.00"))

    def test_hkd_deposit_increases_hk_cash_only(self):
        self.db.add_all(
            [
                self._trade("HKD", "Deposit", 0, 1000, date(2026, 11, 3), commission=0),
                self._trade("HKEX:03121", "Buy", 100, 5, date(2026, 11, 3), commission=0),
                self._trade(None, "Deposit", 0, 50, date(2026, 11, 3), commission=0),
            ]
        )
        self.db.commit()
        with patch.object(ledger, "get_quotes", return_value={"HKEX:03121": {"price": 5, "prev_close": 5}}):
            hk = ledger.compute_summary(self.db)
        self.assertEqual(hk["cash"], Decimal("500"))
        self.assertEqual(hk["net_invested"], Decimal("1000"))
        us_token = apply_market("us")
        try:
            with patch.object(ledger, "get_quotes", return_value={}):
                us = ledger.compute_summary(self.db)
            self.assertEqual(us["cash"], Decimal("50"))
            self.assertEqual(us["net_invested"], Decimal("50"))
        finally:
            clear_market(us_token)

    def test_closed_hk_holding_uses_stored_close(self):
        self.db.add(self._trade("HKEX:07709", "Buy", 100, 16, date(2026, 12, 10), commission=0))
        self.db.add_all(
            [
                DailyBar(symbol="07709.HK", bar_date=date(2026, 12, 10), close=Decimal("16.04")),
                DailyBar(symbol="07709.HK", bar_date=date(2026, 12, 11), close=Decimal("13.65")),
            ]
        )
        self.db.commit()
        stale = {
            "HKEX:07709": {
                "price": Decimal("16.15"),
                "prev_close": Decimal("15.41"),
                "price_as_of": datetime(2026, 12, 10, 15, 38),
            }
        }
        with (
            patch.object(ledger, "get_quotes", return_value=stale),
            patch("app.services.bars.session_closed", return_value=True),
            patch("app.services.price_history.unfinished_session", return_value=None),
            patch("app.services.price_history.history_through", return_value=date(2026, 12, 11)),
        ):
            holdings = ledger.compute_holdings(self.db)
        row = holdings["items"][0]
        self.assertEqual(row["last_price"], Decimal("13.65"))
        self.assertEqual(row["prev_close"], Decimal("16.04"))
        self.assertEqual(holdings["total_market_value"], Decimal("1365.00"))


if __name__ == "__main__":
    unittest.main()
