from datetime import date, datetime, timezone
import json
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.database import Base
from app.models.entities import DailyBar, IndicatorTrendCache, PositionStop
from app.services import dingtalk, indicator_monitor
from app.services.bars import _cn_bar_from_quote
from app.services.indicator_monitor import (
    _decode,
    _encode,
    _latest_price_label,
    _market_open,
    _monitored_symbols,
    _notified_price,
    _pack_notified,
    _price_moved_enough,
    _ready_state,
    _signal_state,
    _transition_labels,
    _valid_bar,
    cached_indicator_history,
)
from app.services.price_history import history_version
from app.services.signals import INDICATOR_COLUMNS_VERSION


class IndicatorMonitorTest(unittest.TestCase):
    def test_latest_price_includes_daily_change_without_a_quote_request(self):
        cases = [
            ({"close": 123.45, "day_change_percent": 2.3}, "123.45（+2.30%）"),
            ({"close": 123.45, "day_change_percent": -2.3}, "123.45（-2.30%）"),
            ({"close": 123.45, "day_change_percent": 0}, "123.45（0.00%）"),
            ({"close": 10.5, "prev_close": 10}, "10.50（+5.00%）"),
            ({"close": 10.5, "open": 10}, "10.50（—）"),
            ({"close": 10.5, "prev_close": 0}, "10.50（—）"),
            ({"close": 10.5, "day_change_percent": float("nan"), "prev_close": 10}, "10.50（+5.00%）"),
            ({"close": 10.5, "day_change_percent": float("inf")}, "10.50（—）"),
            ({"close": None}, "—（—）"),
        ]
        for point, expected in cases:
            with self.subTest(point=point):
                self.assertEqual(_latest_price_label(point), expected)

    def test_signal_message_shows_daily_change_after_latest_price(self):
        payload = {"points": [{"close": 10.5, "day_change_percent": 5}]}
        title, content = indicator_monitor._signal_message("SSE:512890", "ETF", payload, ["买入信号"])
        self.assertEqual(title, "ETF 指标信号")
        self.assertIn("- 最新价：10.50（+5.00%）", content)

    def test_signal_message_shows_avwap_and_vs_anchor(self):
        payload = {
            "points": [
                {
                    "close": 10.5,
                    "day_change_percent": 5,
                    "anchor_vwap": 10.2,
                    "vs_anchor": 2.9,
                }
            ]
        }
        _title, content = indicator_monitor._signal_message("SSE:512890", "ETF", payload, ["买入信号"])
        self.assertIn("- AVWAP：10.2（距锚：2.9%）", content)

    def test_payload_cache_round_trip(self):
        engine = create_engine("sqlite://")
        IndicatorTrendCache.__table__.create(engine)
        DailyBar.__table__.create(engine)
        db = sessionmaker(bind=engine)()
        payload = {"symbol": "NASDAQ:QQQ", "points": [{"date": "2026-11-19", "close": 42.5}]}
        payload["_history_source_version"] = history_version(db, "NASDAQ:QQQ")
        payload["_indicator_columns_version"] = INDICATOR_COLUMNS_VERSION
        db.add(IndicatorTrendCache(symbol="NASDAQ:QQQ", payload_blob=_encode(payload)))
        db.commit()

        self.assertEqual(_decode(db.get(IndicatorTrendCache, "NASDAQ:QQQ").payload_blob), payload)
        self.assertEqual(cached_indicator_history(db, "nasdaq:qqq"), payload)
        payload.pop("_indicator_columns_version")
        db.get(IndicatorTrendCache, "NASDAQ:QQQ").payload_blob = _encode(payload)
        db.commit()
        self.assertIsNone(cached_indicator_history(db, "NASDAQ:QQQ"))
        db.close()

    def test_market_calendar_and_bar_validation(self):
        us_open = datetime(2026, 11, 19, 15, 0, tzinfo=timezone.utc)
        self.assertTrue(_market_open("us", us_open))
        self.assertFalse(_market_open("cn", us_open))
        self.assertEqual(_valid_bar({"o": 10, "h": 11, "l": 9, "c": 10.5, "v": 100}), (True, ""))
        self.assertFalse(_valid_bar({"o": 10, "h": 9, "l": 8, "c": 10.5, "v": 100})[0])

    def test_ready_rules_become_monitor_state(self):
        payload = {
            "points": [
                {
                    "date": "2026-11-19",
                    "close": 10,
                    "stop_candle": "锤子线",
                    "signal": "squeeze",
                    "vol_squeeze": True,
                    "strategies": [{"id": "buy-1", "name": "均线交叉", "ready": True}],
                    "sells": [{"id": "sell-1", "name": "均线死叉", "ready": False}],
                }
            ]
        }
        state, labels = _ready_state(payload, None, None)
        self.assertEqual(
            state,
            {
                "buy:buy-1": "买入/加仓信号：均线交叉",
                "candle:stop:锤子线": "止损K线：锤子线",
                "volume:squeeze": "量能信号：缩量推升",
                "volatility:squeeze": "波动率信号：布林带宽创120日新低，进入变盘蓄势",
            },
        )
        self.assertEqual(labels, list(state.values()))

    def test_buy_and_sell_rule_disappearance_is_reported(self):
        notified = {
            "buy:ma": "买入/加仓信号：均线交叉",
            "sell:rsi": "卖出信号：RSI超买",
            "volume:squeeze": "量能信号：缩量推升",
        }
        self.assertEqual(
            _transition_labels({}, notified),
            [
                "买入/加仓规则由成立变为消失：均线交叉",
                "卖出规则由成立变为消失：RSI超买",
                "信号已消失：量能信号：缩量推升",
            ],
        )

    def test_identical_results_ignore_state_key_order(self):
        current = {"buy:ma": "买入/加仓信号：均线交叉", "volume:squeeze": "量能信号：缩量推升"}
        self.assertEqual(_transition_labels(current, dict(reversed(list(current.items())))), [])

    def test_changed_result_with_the_same_signal_key_is_reported(self):
        self.assertEqual(
            _transition_labels({"risk:stop": "触及自设止损 9.75"}, {"risk:stop": "触及自设止损 9.50"}),
            ["触及自设止损 9.75"],
        )

    def test_transition_labels_ignore_reserved_notified_price_key(self):
        current = {"buy:ma": "买入/加仓信号：均线交叉"}
        notified = {**current, "_notified_price": "10.000000"}
        self.assertEqual(_transition_labels(current, notified), [])
        self.assertEqual(_signal_state(notified), current)
        self.assertEqual(_notified_price(notified), 10.0)

    def test_price_moved_enough_requires_half_percent_from_last_notify(self):
        self.assertFalse(_price_moved_enough(10.04, 10.0))
        self.assertTrue(_price_moved_enough(10.05, 10.0))
        self.assertTrue(_price_moved_enough(9.95, 10.0))
        self.assertTrue(_price_moved_enough(10.0, None))

    def test_monitor_uses_position_scope_without_watchlist(self):
        db = MagicMock()
        eligible = ["NASDAQ:RKLB", "SSE:601012"]
        with patch("app.services.indicator_monitor.position_symbols", return_value=eligible) as scope:
            self.assertEqual(_monitored_symbols(db), eligible)
        self.assertEqual(scope.call_args.args[0], db)
        self.assertEqual(len(scope.call_args.args), 2)
        self.assertEqual(scope.call_args.kwargs, {"include_closed": False})

    def test_cn_quote_becomes_session_bar(self):
        fields = [""] * 40
        fields[3] = "18.20"
        fields[5] = "18.00"
        fields[6] = "1200"
        fields[30] = "2026-11-20 10:15:00"
        fields[33] = "18.50"
        fields[34] = "17.90"
        fields[37] = "220.5"
        text = f'v_sh601012="{"~".join(fields)}";'
        bar = _cn_bar_from_quote(text, "sh601012", datetime(2026, 11, 20).date())
        self.assertEqual(bar["d"], "2026-11-20")
        self.assertEqual(bar["c"], 18.2)
        self.assertEqual(bar["v"], 120000)
        self.assertEqual(bar["dol"], 2205000)


class IndicatorNotificationTest(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        Base.metadata.create_all(self.engine)
        self.sessions = sessionmaker(bind=self.engine)
        self.symbol = "SSE:601012"
        self.buy_state = {"buy:ma": "买入/加仓信号：均线交叉"}
        self.point = {
            "date": "2026-11-19",
            "close": 10,
            "strategies": [{"id": "ma", "name": "均线交叉", "ready": True}],
            "sells": [],
        }
        self.payload = {"symbol": self.symbol, "points": [self.point]}
        replacements = {
            "session_factory": patch.object(indicator_monitor, "SessionLocal", self.sessions),
            "build": patch.object(indicator_monitor, "build_indicator_history", return_value=self.payload),
            "configured": patch.object(dingtalk, "configured", return_value=True),
            "send": patch.object(dingtalk, "send_markdown", return_value=True),
            "errors": patch.object(indicator_monitor, "_record_error"),
        }
        for name, replacement in replacements.items():
            setattr(self, name, replacement.start())
            self.addCleanup(replacement.stop)

    def tearDown(self):
        self.errors.assert_not_called()
        self.engine.dispose()

    def _refresh(self, symbol=None, **point_values):
        self.point.update(point_values)
        symbol = symbol or self.symbol
        self.payload["symbol"] = symbol
        price = float(self.point["close"])
        indicator_monitor._refresh_symbol(symbol, {
            "d": self.point["date"], "o": price, "h": price + 1,
            "l": price - 1, "c": price, "v": 100,
        })

    def _save_notified(self, state):
        with self.sessions() as db:
            row = db.get(IndicatorTrendCache, self.symbol) or IndicatorTrendCache(symbol=self.symbol)
            row.notified_state_json = json.dumps(state, ensure_ascii=False)
            db.add(row)
            db.commit()

    def _notified(self, symbol=None):
        with self.sessions() as db:
            row = db.get(IndicatorTrendCache, symbol or self.symbol)
            if row is None or row.notified_state_json is None:
                return None
            return _signal_state(json.loads(row.notified_state_json))

    def _notified_px(self, symbol=None):
        with self.sessions() as db:
            row = db.get(IndicatorTrendCache, symbol or self.symbol)
            if row is None or row.notified_state_json is None:
                return None
            return _notified_price(json.loads(row.notified_state_json))

    def _prime(self):
        with (
            patch.object(indicator_monitor, "_monitored_symbols", return_value=[self.symbol]),
            patch.object(indicator_monitor, "cached_indicator_history", return_value=None),
            patch.object(indicator_monitor._stop, "is_set", return_value=False),
        ):
            self.assertEqual(indicator_monitor.prime_indicator_caches(), 1)

    def test_unchanged_signals_are_not_resent_across_trading_days_and_small_price_changes(self):
        self._refresh()
        self.assertEqual(self._notified_px(), 10.0)
        self._refresh(date="2026-11-20", close=10.01, rsi=55, day_change_percent=1)
        self._refresh(date="2026-11-23", close=10.04, rsi=56, day_change_percent=-2)
        self.send.assert_called_once()
        self.assertEqual(self._notified(), self.buy_state)
        with self.sessions() as db:
            self.assertEqual(db.get(IndicatorTrendCache, self.symbol).session_date, date(2026, 11, 23))

    def test_half_percent_price_move_resends_with_same_content_shape(self):
        self._refresh()
        self.send.assert_called_once()
        self._refresh(close=10.04)
        self.send.assert_called_once()
        self._refresh(close=10.05)
        self.assertEqual(self.send.call_count, 2)
        self.assertIn("买入/加仓信号：均线交叉", self.send.call_args.args[1])
        self.assertIn("- 最新价：10.05", self.send.call_args.args[1])
        self.assertEqual(self._notified_px(), 10.05)

    def test_legacy_notified_state_without_price_is_seeded_not_treated_as_first_push(self):
        self._save_notified(self.buy_state)
        sells = [{"id": "rsi", "name": "RSI超买", "ready": True}]
        self._refresh(close=10.01, sells=sells)
        self.send.assert_not_called()
        self.assertEqual(self._notified(), self.buy_state)
        self.assertEqual(self._notified_px(), 10.01)
        self._refresh(close=10.07, sells=sells)
        self.send.assert_called_once()
        self.assertIn("卖出信号：RSI超买", self.send.call_args.args[1])
        self.assertEqual(self._notified_px(), 10.07)

    def test_identical_signals_are_deduplicated_per_symbol_not_globally(self):
        symbols = [self.symbol, "SZSE:000001", "HKEX:00005"]
        for symbol in symbols:
            self._refresh(symbol)
        for symbol in symbols:
            self._refresh(symbol, date="2026-11-20", close=10.01)
        self.assertEqual(self.send.call_count, len(symbols))
        for symbol in symbols:
            self.assertEqual(self._notified(symbol), self.buy_state)

    def test_us_symbols_do_not_send_dingtalk_but_absorb_state(self):
        us_symbol = "NASDAQ:RKLB"
        self._refresh(us_symbol)
        self._refresh(us_symbol, date="2026-11-20", close=10.05)
        self.send.assert_not_called()
        self.assertEqual(self._notified(us_symbol), self.buy_state)
        self.assertEqual(self._notified_px(us_symbol), 10.05)

    def test_same_price_signal_changes_wait_for_half_percent_move(self):
        self._refresh()
        sells = [{"id": "rsi", "name": "RSI超买", "ready": True}]
        self._refresh(sells=sells)
        self._refresh()
        self.send.assert_called_once()
        self._refresh(close=10.05, sells=sells)
        self.assertEqual(self.send.call_count, 2)
        self.assertIn("卖出信号：RSI超买", self.send.call_args.args[1])
        self._refresh(close=10.05, sells=[])
        self.assertEqual(self.send.call_count, 2)
        self._refresh(close=10.11, sells=[])
        self.assertEqual(self.send.call_count, 3)
        self.assertIn("卖出规则由成立变为消失：RSI超买", self.send.call_args.args[1])

    def test_changed_stop_threshold_waits_for_half_percent_move(self):
        with self.sessions() as db:
            db.add(PositionStop(portfolio_id=1, symbol=self.symbol, stop_price=9.50))
            db.commit()
        self._refresh(close=9)
        with self.sessions() as db:
            db.query(PositionStop).one().stop_price = 9.75
            db.commit()
        self._refresh(close=9)
        self.send.assert_called_once()
        self._refresh(close=9.05)
        self.assertEqual(self.send.call_count, 2)
        self.assertIn("触及自设止损 9.75", self.send.call_args.args[1])

    def test_failed_delivery_is_retried_without_advancing_the_last_successful_result(self):
        self._save_notified(_pack_notified(self.buy_state, 10.0))
        self.point["sells"] = [{"id": "rsi", "name": "RSI超买", "ready": True}]
        self.send.side_effect = [False, True]
        self._refresh(close=10.05)
        self.assertEqual(self._notified(), self.buy_state)
        self.assertEqual(self._notified_px(), 10.0)
        self._refresh(close=10.05)
        self._refresh(close=10.05)
        self.assertEqual(self.send.call_count, 2)
        self.assertEqual(self._notified(), {**self.buy_state, "sell:rsi": "卖出信号：RSI超买"})
        self.assertEqual(self._notified_px(), 10.05)

    def test_failed_disappearance_keeps_baseline_until_retry_succeeds(self):
        self.point["strategies"] = []
        self._refresh(signal="squeeze")
        volume_state = {"volume:squeeze": "量能信号：缩量推升"}
        self.assertEqual(self._notified(), volume_state)
        self.send.return_value = False
        self._refresh(signal=None, close=10.05)
        self.assertEqual(self._notified(), volume_state)
        self.assertEqual(self._notified_px(), 10.0)
        self.assertEqual(self.send.call_count, 2)
        self.send.return_value = True
        self._refresh(signal=None, close=10.05)
        self.assertEqual(self.send.call_count, 3)
        self.assertEqual(self._notified(), {})
        self.assertEqual(self._notified_px(), 10.05)
        # Same price, signal returns: wait for another 0.5% move.
        self._refresh(signal="squeeze", close=10.05)
        self.assertEqual(self.send.call_count, 3)

    def test_volume_and_volatility_result_changes_wait_for_half_percent_move(self):
        self.point["strategies"] = []
        self._refresh(signal="squeeze", vol_squeeze=True, stop_candle="锤子线")
        self._refresh()
        self.send.assert_called_once()
        self._refresh(signal=None, vol_squeeze=False, stop_candle=None)
        self.send.assert_called_once()
        self._refresh(signal=None, vol_squeeze=False, stop_candle=None, close=10.05)
        self.assertEqual(self.send.call_count, 2)
        self.assertEqual(self._notified(), {})
        self.assertIn("信号已消失：量能信号：缩量推升", self.send.call_args.args[1])
        self.assertIn("信号已消失：止损K线：锤子线", self.send.call_args.args[1])
        self.assertIn("信号已消失：波动率信号", self.send.call_args.args[1])
        self._refresh(signal="squeeze", vol_squeeze=True, stop_candle="锤子线", close=10.11)
        self.assertEqual(self.send.call_count, 3)

    def test_disabling_notifications_preserves_the_last_successful_result(self):
        self._save_notified(_pack_notified(self.buy_state, 10.0))
        self.configured.return_value = False
        self._refresh(close=10.05, sells=[{"id": "rsi", "name": "RSI超买", "ready": True}])
        self.send.assert_not_called()
        self.assertEqual(self._notified(), self.buy_state)
        self.assertEqual(self._notified_px(), 10.0)
        self.configured.return_value = True
        self._refresh(close=10.05)
        self._refresh(close=10.05)
        self.send.assert_called_once()

    def test_first_live_signal_is_not_marked_delivered_while_notifications_are_disabled(self):
        self.configured.return_value = False
        self._refresh()
        self.assertIsNone(self._notified())
        self.configured.return_value = True
        self._refresh()
        self._refresh()
        self.send.assert_called_once()

    def test_notification_rechecks_the_latest_persisted_result_before_sending(self):
        self.configured.side_effect = self._record_other_delivery
        self._refresh()
        self.send.assert_not_called()
        self.assertEqual(self._notified(), self.buy_state)

    def _record_other_delivery(self):
        self._save_notified(_pack_notified(self.buy_state, 10.0))
        return True

    def test_cache_priming_preserves_last_delivery_and_does_not_repeat_it_at_open(self):
        volume_state = {"volume:squeeze": "量能信号：缩量推升"}
        self._save_notified(_pack_notified(volume_state, 10.0))
        self._prime()
        self.send.assert_not_called()
        self.assertEqual(self._notified(), volume_state)
        self._refresh(strategies=[], signal="squeeze", date="2026-11-20", close=10.01)
        self.send.assert_not_called()

    def test_cache_priming_does_not_hide_a_changed_live_result(self):
        self._save_notified(_pack_notified(self.buy_state, 10.0))
        self.point["sells"] = [{"id": "rsi", "name": "RSI超买", "ready": True}]
        self._prime()
        self.send.assert_not_called()
        self.assertEqual(self._notified(), self.buy_state)
        self._refresh(close=10.05)
        self._refresh(close=10.05)
        self.send.assert_called_once()

    def test_cache_priming_does_not_mark_an_unsent_result_as_delivered(self):
        self._prime()
        self.send.assert_not_called()
        self.assertIsNone(self._notified())
        self._refresh()
        self._refresh()
        self.send.assert_called_once()


class DingTalkTest(unittest.TestCase):
    @patch("app.services.dingtalk.requests.post")
    def test_signed_markdown(self, post):
        response = MagicMock()
        response.json.return_value = {"errcode": 0, "errmsg": "ok"}
        post.return_value = response
        config = SimpleNamespace(
            dingtalk_webhook_url="https://oapi.dingtalk.com/robot/send?access_token=test",
            dingtalk_secret="secret",
        )
        with patch("app.services.dingtalk.get_settings", return_value=config):
            self.assertTrue(dingtalk.send_markdown("标题", "正文"))
        called_url = post.call_args.args[0]
        self.assertIn("timestamp=", called_url)
        self.assertIn("sign=", called_url)


if __name__ == "__main__":
    unittest.main()
