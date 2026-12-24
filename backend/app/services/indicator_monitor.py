from __future__ import annotations

import json
import logging
import math
import threading
import time
import zlib
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.database import SessionLocal
from app.models.entities import IndicatorTrendCache, PositionStop, SymbolMeta
from app.services import dingtalk
from app.services.bars import bar_key, chart_session_bar, cn_session_bars, hk_session_bars, open_session_bars
from app.services.market_scope import market_of
from app.services.position_scope import position_symbols
from app.services.price_history import history_version
from app.services.signals import INDICATOR_COLUMNS_VERSION, _load_bars, build_indicator_history

logger = logging.getLogger(__name__)
settings = get_settings()

_stop = threading.Event()
_thread: threading.Thread | None = None
_calendars: dict[str, object] = {}
_CALENDAR_NAMES = {"us": "XNYS", "cn": "XSHG", "hk": "XHKG"}
# DingTalk only after the live price moves this far from the last successful push.
_NOTIFY_MOVE_RATIO = 0.005
_NOTIFIED_PRICE_KEY = "_notified_price"


def _encode(payload: dict) -> bytes:
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return zlib.compress(raw, level=6)


def _decode(blob: bytes | None) -> dict | None:
    if not blob:
        return None
    try:
        return json.loads(zlib.decompress(blob).decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None


def cached_indicator_history(db: Session, symbol: str) -> dict | None:
    symbol = symbol.strip().upper()
    row = db.get(IndicatorTrendCache, symbol)
    payload = _decode(row.payload_blob) if row else None
    if payload is not None:
        if payload.get("_indicator_columns_version") != INDICATOR_COLUMNS_VERSION:
            return None
        if payload.get("_history_source_version") != history_version(db, symbol):
            return None
    return payload


def _monitored_symbols(db: Session) -> list[str]:
    return position_symbols(db, settings.default_portfolio_id, include_closed=False)


def _dingtalk_enabled_for(symbol: str) -> bool:
    """US holdings stay monitored, but DingTalk pushes are CN/HK only."""
    return market_of(symbol) != "us"


def _market_open(market: str, now: datetime | None = None) -> bool:
    """Exchange-calendar check avoids weekends and holidays.

    A-share lunch still collects so the chart keeps today's morning print.
    """
    try:
        import exchange_calendars as xcals
        import pandas as pd

        calendar = _calendars.get(market)
        if calendar is None:
            calendar = xcals.get_calendar(_CALENDAR_NAMES[market])
            _calendars[market] = calendar
        stamp = pd.Timestamp(now or datetime.now(timezone.utc))
        if stamp.tzinfo is None:
            stamp = stamp.tz_localize("UTC")
        else:
            stamp = stamp.tz_convert("UTC")
        # CN/HK lunch is still the same session; keep attaching today's bar.
        ignore_breaks = market in {"cn", "hk"}
        return bool(calendar.is_open_on_minute(stamp.floor("min"), ignore_breaks=ignore_breaks))
    except Exception as exc:
        logger.warning("indicator monitor calendar failed for %s: %s", market, type(exc).__name__)
        return False


def _valid_bar(bar: dict | None) -> tuple[bool, str]:
    if not bar:
        return False, "当前交易分钟没有取得行情"
    try:
        opened = float(bar["o"])
        high = float(bar["h"])
        low = float(bar["l"])
        close = float(bar["c"])
        volume = float(bar.get("v") or 0)
    except (KeyError, TypeError, ValueError):
        return False, "行情字段缺失或不是数字"
    if not all(math.isfinite(value) for value in (opened, high, low, close, volume)):
        return False, "行情包含非有限数字"
    if min(opened, high, low, close) <= 0 or volume < 0:
        return False, "行情包含非正价格或负成交量"
    if low > min(opened, close) or high < max(opened, close) or low > high:
        return False, "行情的开高低收关系异常"
    return True, ""


def _ready_state(
    payload: dict,
    stop: PositionStop | None,
    previous: IndicatorTrendCache | None,
) -> tuple[dict[str, str], list[str]]:
    if payload.get("history_pending"):
        return {}, []
    points = payload.get("points") or []
    if not points:
        return {}, []
    point = points[-1]
    current: dict[str, str] = {}
    lines: list[str] = []
    for rule in point.get("strategies") or []:
        if rule.get("ready"):
            key = f"buy:{rule.get('id') or rule.get('name')}"
            current[key] = f"买入/加仓信号：{rule.get('name')}"
    for rule in point.get("sells") or []:
        if rule.get("ready"):
            key = f"sell:{rule.get('id') or rule.get('name')}"
            current[key] = f"卖出信号：{rule.get('name')}"
    stop_candle = str(point.get("stop_candle") or "").strip()
    if stop_candle:
        current[f"candle:stop:{stop_candle}"] = f"止损K线：{stop_candle}"
    volume_signal = {
        "squeeze": "缩量推升",
        "distribute": "放量滞涨",
        "shrink_down": "缩量下跌",
    }.get(str(point.get("signal") or ""))
    if volume_signal:
        current[f"volume:{point['signal']}"] = f"量能信号：{volume_signal}"
    if point.get("vol_squeeze"):
        current["volatility:squeeze"] = "波动率信号：布林带宽创120日新低，进入变盘蓄势"
    price = float(point.get("close") or 0)
    if stop and stop.stop_price is not None and price <= float(stop.stop_price):
        current["risk:stop"] = f"触及自设止损 {float(stop.stop_price):.2f}"
    if stop and stop.take_profit_price is not None and price >= float(stop.take_profit_price):
        current["risk:take-profit"] = f"触及自设止盈 {float(stop.take_profit_price):.2f}"
    if (
        previous
        and previous.last_price is not None
        and previous.snapshot_at is not None
        and previous.session_date is not None
        and str(previous.session_date) == str(point.get("date") or "")
    ):
        old = float(previous.last_price)
        minutes = (datetime.utcnow() - previous.snapshot_at).total_seconds() / 60
        if old > 0 and minutes <= 5 and abs(price / old - 1) >= 0.05:
            move = (price / old - 1) * 100
            current["anomaly:minute-jump"] = f"分钟价格跳变 {move:+.1f}%（{old:.2f} → {price:.2f}）"
    lines.extend(current.values())
    return current, lines


def _state(raw: str | None) -> dict[str, str]:
    try:
        value = json.loads(raw or "{}")
        return value if isinstance(value, dict) else {}
    except json.JSONDecodeError:
        return {}


def _signal_state(notified: dict[str, str]) -> dict[str, str]:
    """Signal keys only; reserved keys like the last notified price are ignored."""
    return {key: label for key, label in notified.items() if not str(key).startswith("_")}


def _notified_price(notified: dict[str, str]) -> float | None:
    raw = notified.get(_NOTIFIED_PRICE_KEY)
    if raw is None or raw == "":
        return None
    try:
        price = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(price) or price <= 0:
        return None
    return price


def _pack_notified(current: dict[str, str], price: float) -> dict[str, str]:
    packed = dict(current)
    packed[_NOTIFIED_PRICE_KEY] = f"{float(price):.6f}"
    return packed


def _price_moved_enough(price: float, prior: float | None) -> bool:
    """True when there is no prior push price, or the move since that push is >= 0.5%."""
    if not math.isfinite(price) or price <= 0:
        return False
    if prior is None or prior <= 0:
        return True
    return abs(price / prior - 1) >= _NOTIFY_MOVE_RATIO


def _seed_notified_price(notified: dict[str, str], price: float) -> dict[str, str]:
    """Attach a notify baseline price without changing the signal snapshot."""
    return _pack_notified(_signal_state(notified), price)


def _transition_labels(current: dict[str, str], notified: dict[str, str]) -> list[str]:
    notified = _signal_state(notified)
    labels = [label for key, label in current.items() if notified.get(key) != label]
    for key, old_label in notified.items():
        if key in current:
            continue
        if key.startswith(("buy:", "sell:")):
            name = old_label.split("：", 1)[-1]
            side = "买入/加仓规则" if key.startswith("buy:") else "卖出规则"
            labels.append(f"{side}由成立变为消失：{name}")
        else:
            labels.append(f"信号已消失：{old_label}")
    return labels


def _latest_price_label(point: dict) -> str:
    try:
        price = float(point.get("close"))
    except (TypeError, ValueError):
        return "—（—）"
    if not math.isfinite(price) or price <= 0:
        return "—（—）"
    try:
        change = float(point.get("day_change_percent"))
    except (TypeError, ValueError):
        change = math.nan
    if not math.isfinite(change):
        try:
            previous = float(point.get("prev_close"))
            change = (price / previous - 1) * 100 if math.isfinite(previous) and previous > 0 else math.nan
        except (TypeError, ValueError):
            change = math.nan
    if not math.isfinite(change):
        return f"{price:.2f}（—）"
    change = round(change, 2)
    percent = f"{change:+.2f}%" if change else "0.00%"
    return f"{price:.2f}（{percent}）"


def _signal_message(symbol: str, name: str | None, payload: dict, labels: list[str]) -> tuple[str, str]:
    point = (payload.get("points") or [{}])[-1]
    title = f"{name or symbol} 指标信号"
    content = [
        f"**{name or symbol}** `{symbol}`",
        f"- 时间：{datetime.now().astimezone().strftime('%Y-%m-%d %H:%M:%S %Z')}",
        f"- 最新价：{_latest_price_label(point)}",
    ]
    if point.get("rsi") is not None:
        content.append(f"- RSI(14)：{point['rsi']}")
    if point.get("ma20") is not None:
        content.append(f"- MA20：{point['ma20']}（偏离 {point.get('vs_ma20')}%）")
    if point.get("anchor_vwap") is not None:
        content.append(f"- AVWAP：{point['anchor_vwap']}（距锚：{point.get('vs_anchor')}%）")
    content.extend(f"- **{label}**" for label in labels)
    content.append("\n仅作规则提醒，不自动下单。")
    return title, "\n".join(content)


def _record_error(symbol: str, message: str) -> None:
    db = SessionLocal()
    try:
        row = db.get(IndicatorTrendCache, symbol)
        if row is None:
            row = IndicatorTrendCache(symbol=symbol)
            db.add(row)
        if row.last_error != message:
            row.error_count = 1
            row.error_notified = 0
        else:
            row.error_count = int(row.error_count or 0) + 1
        row.last_error = message[:512]
        db.commit()
        if row.error_count >= 3 and not row.error_notified and dingtalk.configured():
            if not _dingtalk_enabled_for(symbol):
                row.error_notified = 1
                db.commit()
            else:
                sent = dingtalk.send_markdown(
                    f"{symbol} 指标采集异常",
                    f"**{symbol}** 连续 {row.error_count} 次采集失败：{message}\n\n系统会继续每分钟重试。",
                )
                if sent:
                    row.error_notified = 1
                    db.commit()
    finally:
        db.close()


def _refresh_symbol(symbol: str, session_bar: dict | None) -> None:
    valid, problem = _valid_bar(session_bar)
    if not valid:
        _record_error(symbol, problem)
        return
    try:
        payload = build_indicator_history(
            symbol,
            limit=40,
            session_bar=session_bar,
            fetch_session_bar=False,
        )
        if payload.get("history_pending"):
            _record_error(symbol, "已归档日线待补齐，暂不使用过期历史生成实时信号")
            return
        points = payload.get("points") or []
        if not points:
            _record_error(symbol, "指标计算没有返回数据点")
            return
        point = points[-1]
        price = float(point.get("close") or 0)
        db = SessionLocal()
        try:
            row = db.get(IndicatorTrendCache, symbol)
            was_error = bool(row and row.error_notified)
            stop = (
                db.query(PositionStop)
                .filter(
                    PositionStop.portfolio_id == settings.default_portfolio_id,
                    PositionStop.symbol == symbol,
                )
                .one_or_none()
            )
            current, _all_labels = _ready_state(payload, stop, row)
            if row is None:
                row = IndicatorTrendCache(symbol=symbol)
                db.add(row)
            row.payload_blob = _encode(payload)
            row.session_date = datetime.strptime(point["date"], "%Y-%m-%d").date()
            row.snapshot_at = datetime.utcnow()
            row.last_price = Decimal(str(price))
            row.signal_state_json = json.dumps(current, ensure_ascii=False, separators=(",", ":"))
            row.error_count = 0
            row.last_error = None
            row.error_notified = 0
            db.commit()

            meta = db.query(SymbolMeta).filter(SymbolMeta.symbol == symbol).one_or_none()
            notify = dingtalk.configured() and _dingtalk_enabled_for(symbol)
            if was_error and notify:
                dingtalk.send_markdown(
                    f"{meta.name if meta and meta.name else symbol} 指标采集恢复",
                    f"`{symbol}` 已恢复每分钟指标采集，最新价 {_latest_price_label(point)}。",
                )
            if dingtalk.configured():
                db.refresh(row, with_for_update=True)
                notified = _state(row.notified_state_json)
                prior_price = _notified_price(notified)
                # Old rows already had a DingTalk baseline but no stored price.
                # Seed current price quietly so signal flicker does not look like a first push.
                if prior_price is None and _signal_state(notified):
                    seed_price = float(row.last_price) if row.last_price is not None else price
                    if math.isfinite(seed_price) and seed_price > 0:
                        row.notified_state_json = json.dumps(
                            _seed_notified_price(notified, seed_price),
                            ensure_ascii=False,
                            separators=(",", ":"),
                        )
                        db.commit()
                        notified = _state(row.notified_state_json)
                        prior_price = _notified_price(notified)
                transition_labels = _transition_labels(current, notified)
                # First push still needs a signal change; later pushes require a
                # >=0.5% move from the last successfully notified price.
                moved = _price_moved_enough(price, prior_price)
                if prior_price is None:
                    should_send = bool(transition_labels)
                    labels = transition_labels
                else:
                    should_send = moved
                    labels = transition_labels if transition_labels else list(current.values())
                if should_send:
                    packed = _pack_notified(current, price)
                    if notify:
                        title, content = _signal_message(
                            symbol,
                            meta.name if meta else None,
                            payload,
                            labels,
                        )
                        if dingtalk.send_markdown(title, content):
                            row.notified_state_json = json.dumps(
                                packed, ensure_ascii=False, separators=(",", ":")
                            )
                    else:
                        # Absorb US pushes so they do not queue for a later send.
                        row.notified_state_json = json.dumps(
                            packed, ensure_ascii=False, separators=(",", ":")
                        )
                db.commit()
        finally:
            db.close()
    except Exception as exc:
        logger.exception("indicator monitor failed for %s", symbol)
        _record_error(symbol, f"{type(exc).__name__}: {str(exc)[:420]}")


def prime_indicator_caches() -> int:
    """Rebuild missing or obsolete latest pages without requesting a live quote."""
    db = SessionLocal()
    try:
        held = _monitored_symbols(db)
        missing = []
        for symbol in held:
            if cached_indicator_history(db, symbol) is None:
                missing.append(symbol)
    finally:
        db.close()
    built = 0
    for symbol in missing:
        if _stop.is_set():
            break
        try:
            payload = build_indicator_history(symbol, limit=40, fetch_session_bar=False)
            points = payload.get("points") or []
            if not points:
                continue
            point = points[-1]
            db = SessionLocal()
            try:
                row = db.get(IndicatorTrendCache, symbol) or IndicatorTrendCache(symbol=symbol)
                stop = (
                    db.query(PositionStop)
                    .filter(
                        PositionStop.portfolio_id == settings.default_portfolio_id,
                        PositionStop.symbol == symbol,
                    )
                    .one_or_none()
                )
                current, _labels = _ready_state(payload, stop, row)
                row.payload_blob = _encode(payload)
                row.session_date = datetime.strptime(point["date"], "%Y-%m-%d").date()
                row.snapshot_at = datetime.utcnow()
                row.last_price = Decimal(str(float(point.get("close") or 0)))
                row.signal_state_json = json.dumps(current, ensure_ascii=False, separators=(",", ":"))
                row.error_count = 0
                row.last_error = None
                row.error_notified = 0
                db.add(row)
                db.commit()
                built += 1
            finally:
                db.close()
        except Exception:
            logger.exception("indicator cache prime failed for %s", symbol)
    return built


def run_indicator_cycle(now: datetime | None = None) -> int:
    db = SessionLocal()
    try:
        held = _monitored_symbols(db)
    finally:
        db.close()
    active = [symbol for symbol in held if _market_open(market_of(symbol), now)]
    if not active:
        return 0

    live: dict[str, dict] = {}
    us_symbols = [symbol for symbol in active if market_of(symbol) == "us"]
    cn_symbols = [symbol for symbol in active if market_of(symbol) == "cn"]
    hk_symbols = [symbol for symbol in active if market_of(symbol) == "hk"]
    if us_symbols:
        live.update(open_session_bars(us_symbols))
    if cn_symbols:
        live.update(cn_session_bars(cn_symbols))
    if hk_symbols:
        live.update(hk_session_bars(hk_symbols))
    for symbol in active:
        key = bar_key(symbol)
        if key in live:
            continue
        try:
            live[key] = chart_session_bar(symbol, _load_bars(symbol, full_market=True, fetch_missing=False))
        except Exception:
            live[key] = None
    for symbol in active:
        if _stop.is_set():
            break
        _refresh_symbol(symbol, live.get(bar_key(symbol)))
    return len(active)


def _loop() -> None:
    interval = max(30, int(settings.indicator_monitor_seconds or 60))
    primed = prime_indicator_caches()
    if primed:
        logger.info("indicator monitor primed %s held symbols", primed)
    while not _stop.is_set():
        started = time.monotonic()
        try:
            count = run_indicator_cycle()
            if count:
                logger.info("indicator monitor refreshed %s held symbols", count)
        except Exception:
            logger.exception("indicator monitor cycle failed")
        elapsed = time.monotonic() - started
        _stop.wait(max(1, interval - elapsed))


def start_indicator_monitor() -> None:
    global _thread
    if not settings.indicator_monitor_enabled:
        logger.warning("indicator monitor is disabled")
        return
    if _thread and _thread.is_alive():
        return
    _stop.clear()
    _thread = threading.Thread(target=_loop, daemon=True, name="indicator-monitor")
    _thread.start()
    logger.warning("indicator monitor started (%ss)", max(30, int(settings.indicator_monitor_seconds or 60)))


def stop_indicator_monitor() -> None:
    _stop.set()
