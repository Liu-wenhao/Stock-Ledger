from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import patch

import unittest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.models.entities import ArmsReading, BreadthDay, MarketBar, MarketSymbol
from app.services import market_bars, sentiment


class AboveMa20BackfillTest(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://")
        for table in (MarketSymbol.__table__, MarketBar.__table__, ArmsReading.__table__, BreadthDay.__table__):
            table.create(engine)
        self.engine = engine
        self.Session = sessionmaker(bind=engine)
        self.db = self.Session()
        self._floor = dict(sentiment._MA_LIST_FLOOR)
        self._book_floor = sentiment._MA_BOOK_FLOOR
        self._narrow_floor = sentiment._MA_NARROW_FLOOR
        sentiment._MA_LIST_FLOOR.update({"us": 2, "cn": 2})
        sentiment._MA_BOOK_FLOOR = 1
        sentiment._MA_NARROW_FLOOR = 1

    def tearDown(self):
        sentiment._MA_LIST_FLOOR.clear()
        sentiment._MA_LIST_FLOOR.update(self._floor)
        sentiment._MA_BOOK_FLOOR = self._book_floor
        sentiment._MA_NARROW_FLOOR = self._narrow_floor
        self.db.close()
        self.engine.dispose()

    def _bars(self, symbol: str, venue: int, tip: date, closes: list[float]) -> None:
        row = MarketSymbol(market="us", symbol=symbol, venue=venue, fetch_state="ok", bars_through=tip)
        self.db.add(row)
        self.db.flush()
        days = [tip - timedelta(days=offset) for offset in range(len(closes) - 1, -1, -1)]
        market_bars.write_bars(
            self.db,
            row.id,
            [(day, close, 100, None, close, close, close) for day, close in zip(days, closes)],
        )
        self.db.commit()

    def _arms(self, day: date, book: str, above: Decimal | None = None) -> None:
        self.db.add(
            ArmsReading(
                market="us",
                bar_date=day,
                phase="pm",
                book=book,
                count=100,
                advancers=40,
                decliners=50,
                unchanged=10,
                universe=book,
                above_ma20=above,
            )
        )
        self.db.add(
            BreadthDay(
                market="us",
                bar_date=day,
                book=book,
                advancers=40,
                decliners=50,
                unchanged=10,
                above_ma20=above,
            )
        )
        self.db.commit()

    def test_session_prices_read_stored_tips(self):
        day = date(2026, 12, 1)
        self._bars("AAA", 105, day, [10.0] * 5)
        prices = market_bars.session_prices(self.db, "us", day)
        self.assertEqual(len(prices), 1)
        self.assertEqual(prices[0]["symbol"], "AAA")
        self.assertEqual(prices[0]["price"], 10.0)
        self.assertEqual(prices[0]["venue"], 105)

    def test_incomplete_days_include_partial_books(self):
        day = date(2026, 12, 4)
        self._arms(day, "nyse", Decimal("45.6"))
        self._arms(day, "nasdaq", None)
        self._arms(day, "us_all", None)
        with patch("app.core.database.SessionLocal", self.Session):
            incomplete = sentiment._incomplete_ma20_days("us")
        self.assertEqual(incomplete, [(day, "pm")])

    def test_fill_uses_store_tips_for_past_day(self):
        day = date(2026, 12, 1)
        # 20 closes ending on day; last print above the prior MA20.
        self._bars("AAA", 105, day, [10.0] * 19 + [20.0])
        self._bars("BBB", 106, day, [10.0] * 19 + [20.0])
        for book in ("us_all", "nyse", "nasdaq"):
            self._arms(day, book, None)

        with (
            patch("app.core.database.SessionLocal", self.Session),
            patch.object(sentiment, "arms_due", return_value=(date(2026, 12, 9), "pm")),
            patch.object(sentiment, "_live_prices", side_effect=AssertionError("past day must not use live list")),
            patch.object(sentiment, "_us_history_ma20_inputs", side_effect=AssertionError("store tips should win")),
        ):
            sentiment._fill_above_ma20("us", day, "pm")

        self.db.expire_all()
        for book in ("us_all", "nyse", "nasdaq"):
            row = self.db.get(ArmsReading, ("us", day, "pm", book))
            chart = self.db.get(BreadthDay, ("us", day, book))
            self.assertIsNotNone(row.above_ma20, book)
            self.assertEqual(float(row.above_ma20), 100.0)
            self.assertEqual(float(chart.above_ma20), 100.0)


if __name__ == "__main__":
    unittest.main()
