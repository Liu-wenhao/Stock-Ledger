from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import date, timedelta
import math
import unittest
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.database import Base
from app.models.entities import IndicatorHistoryCache
from app.services import ak_backtest, indicator_history_cache, signals


class IncrementalIndicatorCacheTest(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.sessions = sessionmaker(bind=self.engine)
        self.db = self.sessions()
        self.symbol = "NYSE:SSG"
        self.bars = [self._bar(index) for index in range(180)]
        self.since = self.bars[0]["d"]
        ak_backtest._advice_cache.clear()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()
        ak_backtest._advice_cache.clear()

    def _bar(self, index):
        close = round(100 + index * 0.2 + math.sin(index / 3) * 3, 6)
        volume = 1000 + index * 13 % 700
        return {
            "d": (date(2026, 1, 1) + timedelta(days=index)).isoformat(),
            "o": close - 0.3, "h": close + 1, "l": close - 1,
            "c": close, "v": volume, "dol": close * volume,
        }

    def _points(self, rows=None, *, completed_count=None, page=None, version=None, source="daily_bar", db=None):
        rows = self.bars if rows is None else rows
        return indicator_history_cache.cached_history_points(
            db or self.db, self.symbol, rows,
            list(range(len(rows) - 40, len(rows))) if page is None else page,
            self.since, completed_count=len(rows) if completed_count is None else completed_count,
            source=source, version=signals.INDICATOR_COLUMNS_VERSION if version is None else version,
        )

    def _payload(self):
        self.db.expire_all()
        row = self.db.get(IndicatorHistoryCache, self.symbol)
        return indicator_history_cache._decode(row.payload_blob)

    def test_repeated_pages_do_not_recalculate_completed_indicators(self):
        with patch.object(signals, "_measure", wraps=signals._measure) as measure:
            first = self._points()
            self.assertEqual(measure.call_count, 40)
            second = self._points()
            self.assertEqual(measure.call_count, 40)
        self.assertEqual(first, second)
        self.assertEqual(self.db.query(IndicatorHistoryCache).count(), 1)

    def test_live_updates_only_calculate_today_and_are_not_persisted(self):
        original = self._points()
        live = self._bar(180)
        rows = [*self.bars, live]
        with patch.object(signals, "_measure", wraps=signals._measure) as measure:
            first = self._points(rows, completed_count=180)
            live["h"] += 2
            live["v"] += 500
            live["dol"] = live["c"] * live["v"]
            second = self._points(rows, completed_count=180)
        self.assertEqual(measure.call_count, 2)
        self.assertEqual(first[:-1], original[1:])
        self.assertEqual(first[:-1], second[:-1])
        self.assertNotEqual(first[-1]["volume"], second[-1]["volume"])
        payload = self._payload()
        self.assertEqual(len(payload["signatures"]), 180)
        self.assertEqual(len(payload["advice"]["rows"]), 180)
        self.assertNotIn(live["d"], payload["points"])

    def test_final_close_is_cached_once_and_keeps_prior_history(self):
        self._points()
        rows = [*self.bars, self._bar(180)]
        self._points(rows, completed_count=180)
        rows[-1]["c"] += 0.5
        rows[-1]["dol"] = rows[-1]["c"] * rows[-1]["v"]
        with patch.object(signals, "_measure", wraps=signals._measure) as measure:
            closed = self._points(rows)
            again = self._points(rows)
        self.assertEqual(measure.call_count, 1)
        self.assertEqual(closed, again)
        self.assertEqual(len(self._payload()["signatures"]), 181)
        self.assertIn(rows[-1]["d"], self._payload()["points"])

    def test_historical_revision_invalidates_affected_days_even_with_same_latest_price(self):
        self._points()
        rows = deepcopy(self.bars)
        rows[160]["h"] += 10
        rows[160]["v"] *= 2
        rows[160]["dol"] *= 2
        with patch.object(signals, "_measure", wraps=signals._measure) as measure:
            revised = self._points(rows)
        self.assertEqual(measure.call_count, 20)
        self.assertEqual(rows[-1]["c"], self.bars[-1]["c"])
        self.db.delete(self.db.get(IndicatorHistoryCache, self.symbol))
        self.db.commit()
        self.assertEqual(revised, self._points(rows))

    def test_pagination_reuses_completed_points_without_changing_marks(self):
        newest = self._points()
        with patch.object(signals, "_measure", wraps=signals._measure) as measure:
            older = self._points(page=list(range(100, 140)))
            self.assertEqual(measure.call_count, 40)
            self.assertEqual(newest, self._points())
            self.assertEqual(older, self._points(page=list(range(100, 140))))
            self.assertEqual(measure.call_count, 40)
        self.assertEqual(len(self._payload()["points"]), 80)

    def test_cache_survives_new_sessions_without_in_memory_advice_state(self):
        expected = self._points()
        self.db.close()
        self.db = self.sessions()
        ak_backtest._advice_cache.clear()
        with (
            patch.object(signals, "_measure", wraps=signals._measure) as measure,
            patch.object(ak_backtest, "wilder_atr", wraps=ak_backtest.wilder_atr) as atr,
        ):
            self.assertEqual(expected, self._points())
        measure.assert_not_called()
        atr.assert_not_called()

    def test_algorithm_version_and_source_changes_rebuild_the_cache(self):
        self._points()
        with patch.object(signals, "_measure", wraps=signals._measure) as measure:
            self._points(version=signals.INDICATOR_COLUMNS_VERSION + 1)
            self._points(version=signals.INDICATOR_COLUMNS_VERSION + 1, source="market_bar")
        self.assertEqual(measure.call_count, 80)

    def test_account_trade_annotations_never_enter_the_shared_cache(self):
        points = self._points()
        points[0]["actual_trades"] = [{"private": "account data"}]
        points[0]["advice"].append({"side": "S", "reason": "account-specific"})
        again = self._points()
        self.assertNotIn("actual_trades", again[0])
        self.assertFalse(any(mark.get("reason") == "account-specific" for mark in again[0]["advice"]))
        self.assertNotIn("actual_trades", self._payload()["points"][points[0]["date"]])

    def test_concurrent_pages_compute_history_only_once(self):
        def request():
            with self.sessions() as db:
                return self._points(db=db)

        with patch.object(signals, "_measure", wraps=signals._measure) as measure:
            with ThreadPoolExecutor(max_workers=2) as pool:
                futures = [pool.submit(request), pool.submit(request)]
                first, second = [future.result(timeout=10) for future in futures]
        self.assertEqual(first, second)
        self.assertEqual(measure.call_count, 40)

    def test_corrupt_payload_rebuilds_from_bars(self):
        expected = self._points()
        row = self.db.get(IndicatorHistoryCache, self.symbol)
        row.payload_blob = b"invalid compressed payload"
        self.db.commit()
        self.assertEqual(expected, self._points())


class IncrementalAdviceStateTest(unittest.TestCase):
    def setUp(self):
        self.bars = []
        for index in range(180):
            close = 100 + math.sin(index / 4) * 10 + index * 0.15
            self.bars.append({
                "d": (date(2026, 1, 1) + timedelta(days=index)).isoformat(),
                "o": close - 0.5, "h": close + 2, "l": close - 2,
                "c": close, "v": 1000 + index * 23 % 900,
            })
        self.since = "2026-02-01"

    def test_incremental_marks_match_a_fresh_walk_during_append_and_live_changes(self):
        cache = {}
        ak_backtest.advice_marks("NYSE:SSG", self.bars[:-1], self.since, cache=cache)
        incremental = ak_backtest.advice_marks("NYSE:SSG", self.bars, self.since, cache=cache)
        self.assertEqual(incremental, ak_backtest.advice_marks("NYSE:SSG", self.bars, self.since, cache={}))
        self.bars[-1]["h"] += 5
        self.bars[-1]["v"] *= 3
        self.assertEqual(
            ak_backtest.advice_marks("NYSE:SSG", self.bars, self.since, cache=cache),
            ak_backtest.advice_marks("NYSE:SSG", self.bars, self.since, cache={}),
        )

    def test_unchanged_history_and_one_live_day_do_not_rewalk_the_whole_series(self):
        cache = {}
        ak_backtest.advice_marks("NYSE:SSG", self.bars[:-1], self.since, cache=cache)
        with patch.object(ak_backtest, "wilder_atr", wraps=ak_backtest.wilder_atr) as atr:
            ak_backtest.advice_marks("NYSE:SSG", self.bars[:-1], self.since, cache=cache)
            atr.assert_not_called()
            ak_backtest.advice_marks("NYSE:SSG", self.bars, self.since, cache=cache)
            self.assertEqual(atr.call_count, 1)
            self.bars[-1]["c"] += 0.5
            ak_backtest.advice_marks("NYSE:SSG", self.bars, self.since, cache=cache)
            self.assertEqual(atr.call_count, 2)

    def test_old_bar_changes_are_detected_when_the_latest_close_is_unchanged(self):
        cache = {}
        ak_backtest.advice_marks("NYSE:SSG", self.bars, self.since, cache=cache)
        self.bars[70]["c"] += 5
        self.bars[70]["h"] += 5
        self.assertEqual(
            ak_backtest.advice_marks("NYSE:SSG", self.bars, self.since, cache=cache),
            ak_backtest.advice_marks("NYSE:SSG", self.bars, self.since, cache={}),
        )


if __name__ == "__main__":
    unittest.main()
