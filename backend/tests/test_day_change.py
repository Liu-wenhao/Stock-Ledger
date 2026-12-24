"""Overview 较前一天 uses the stats calendar: change in account P/L."""

from datetime import date, datetime, time
from decimal import Decimal
import unittest
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.database import Base
from app.models.entities import Trade
from app.services import ledger
from app.services.market_scope import apply_market, clear_market


class _Nav:
    def __init__(self, nav_date, total_pnl, total_value):
        self.nav_date = nav_date
        self.total_pnl = total_pnl
        self.total_value = total_value


class DayChangeAlignmentTest(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.addCleanup(self.engine.dispose)
        self.addCleanup(self.db.close)

    def test_summary_day_change_is_the_calendar_account_delta(self):
        today = date(2026, 12, 11)
        prior = date(2026, 12, 10)
        self.db.add(
            Trade(
                portfolio_id=1,
                symbol="NASDAQ:AAA",
                side="Buy",
                qty=Decimal("10"),
                fill_price=Decimal("10"),
                commission=Decimal("0"),
                closing_time=datetime.combine(prior, time(23, 0)),
            )
        )
        self.db.commit()
        quotes = {"NASDAQ:AAA": {"price": 20, "prev_close": 10}}
        nav = [
            _Nav(prior, Decimal("-100"), Decimal("1000")),
            _Nav(today, Decimal("0"), Decimal("1100")),
        ]

        with (
            patch.object(ledger, "us_equity_session_date", return_value=today),
            patch.object(ledger, "trade_us_session_date", side_effect=lambda dt: dt.date()),
            patch.object(ledger, "get_quotes", return_value=quotes),
            patch.object(ledger, "build_nav_series", return_value=nav),
        ):
            summary = ledger.compute_summary(self.db)

        # Open lot is worth 200 against 100 of cost, so account P/L is 100.
        # Calendar day P/L is that minus yesterday's -100.
        self.assertEqual(summary["total_pnl"], Decimal("100"))
        self.assertEqual(summary["day_change"], Decimal("200.00"))
        self.assertEqual(summary["day_change_percent"], Decimal("20.00"))

    def test_hk_day_change_follows_holding_quotes(self):
        today = date(2026, 12, 16)
        prior = date(2026, 12, 15)
        self.db.add(
            Trade(
                portfolio_id=1,
                symbol="HKEX:07709",
                side="Buy",
                qty=Decimal("300"),
                fill_price=Decimal("10"),
                commission=Decimal("0"),
                closing_time=datetime.combine(date(2026, 12, 14), time(10, 0)),
            )
        )
        self.db.commit()
        quotes = {"HKEX:07709": {"price": Decimal("13.95"), "prev_close": Decimal("13.43")}}
        nav = [
            _Nav(date(2026, 12, 14), Decimal("-8250"), Decimal("26000")),
            _Nav(prior, Decimal("-8675"), Decimal("25700")),
        ]
        token = apply_market("hk")
        try:
            with (
                patch.object(ledger, "us_equity_session_date", return_value=date(2026, 12, 15)),
                patch.object(ledger, "trade_us_session_date", side_effect=lambda dt: dt.date()),
                patch.object(ledger, "get_quotes", return_value=quotes),
                patch.object(ledger, "_mark_hk_session_closes", lambda db, quotes: None),
                patch.object(ledger, "build_nav_series", return_value=nav),
            ):
                summary = ledger.compute_summary(self.db)
        finally:
            clear_market(token)
        self.assertEqual(summary["day_change"], Decimal("156.00"))
        self.assertEqual(summary["day_change_percent"], Decimal("3.87"))

    def test_hk_calendar_keeps_today_on_the_hong_kong_session(self):
        from app.models.entities import DailyNav

        monday = DailyNav(
            portfolio_id=1,
            nav_date=date(2026, 12, 14),
            total_value=Decimal("26133.90"),
            cash=Decimal("16875.90"),
            holdings_value=Decimal("9258"),
            realized_pnl=Decimal("0"),
            total_pnl=Decimal("-8250.54"),
            net_invested=Decimal("34384.44"),
            investment_total=Decimal("0"),
        )
        tuesday = DailyNav(
            portfolio_id=1,
            nav_date=date(2026, 12, 15),
            total_value=Decimal("25708.90"),
            cash=Decimal("16875.90"),
            holdings_value=Decimal("8833"),
            realized_pnl=Decimal("0"),
            total_pnl=Decimal("-8675.54"),
            net_invested=Decimal("34384.44"),
            investment_total=Decimal("0"),
        )
        summary = {
            "portfolio_value": Decimal("25868.90"),
            "cash": Decimal("16875.90"),
            "total_pnl": Decimal("-8515.54"),
            "realized_pnl": Decimal("0"),
            "net_invested": Decimal("34384.44"),
            "day_change": Decimal("154.00"),
        }
        token = apply_market("hk")
        try:
            with (
                patch.object(ledger, "build_nav_series", return_value=[monday, tuesday]),
                patch.object(ledger, "compute_summary", return_value=summary),
                patch.object(ledger, "_live_investment_total", return_value=Decimal("0")),
                patch.object(ledger, "book_session_date", return_value=date(2026, 12, 16)),
            ):
                calendar = ledger.daily_pnl_calendar(self.db, year=2026, month=12)
        finally:
            clear_market(token)
        by_date = {item["date"]: item["pnl"] for item in calendar["items"]}
        self.assertEqual(by_date[date(2026, 12, 15)], Decimal("-425.00"))
        self.assertEqual(by_date[date(2026, 12, 16)], Decimal("154.00"))


if __name__ == "__main__":
    unittest.main()
