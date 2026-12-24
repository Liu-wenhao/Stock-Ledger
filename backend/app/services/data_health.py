from __future__ import annotations

from collections import deque
from datetime import datetime, timedelta, timezone
import hashlib
import logging
import math
import re
import threading
import time

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.database import SessionLocal
from app.models.entities import DataCollectionIssue, DailyBar, IndicatorTrendCache, MarketBar, MarketSymbol
from app.services import dingtalk
from app.services.market_scope import market_of

logger = logging.getLogger(__name__)
SOURCE_LABELS = {
    "quotes": "实时行情",
    "daily_bars": "持仓/清仓日线",
    "market_daily": "全市场日线",
    "indicators": "指标采集",
    "breadth": "市场情绪",
    "monitor": "采集监控",
}
MARKET_LABELS = {"us": "美股", "cn": "A股", "hk": "港股", "": "系统"}
_pending: deque[dict] = deque(maxlen=4096)
_lock = threading.Lock()
_stop = threading.Event()
_wake = threading.Event()
_accepting = threading.Event()
_thread: threading.Thread | None = None
_checked_at: datetime | None = None


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _safe_message(message: str) -> str:
    text = re.sub(r"https?://[^\s<>]+", "[接口地址已隐藏]", str(message))
    text = re.sub(r"(?i)(?:api[_-]?key|access[_-]?token|secret|authorization|password)\s*[=:]\s*[^\s,;]+", "[凭据已隐藏]", text)
    text = re.sub(r"(?i)bearer\s+\S+", "[凭据已隐藏]", text)
    return " ".join(text.split())[:512]


def _key(source: str, market: str, symbol: str) -> str:
    return hashlib.sha256(f"{source}|{market}|{symbol}".encode()).hexdigest()


def _queue(source: str, market: str, symbol: str, code: str | None, message: str) -> None:
    if not _accepting.is_set():
        return
    event = {"source": source, "market": market, "symbol": symbol, "code": code, "message": _safe_message(message)}
    with _lock:
        _pending.append(event)
    _wake.set()


def report_failure(source: str, market: str, symbol: str = "", *, code: str, message: str) -> None:
    _queue(source, market, symbol, code, message)


def report_success(source: str, market: str, symbol: str = "", *, message: str = "数据获取已恢复") -> None:
    _queue(source, market, symbol, None, message)


def _apply(db: Session, event: dict, now: datetime) -> None:
    ident = _key(event["source"], event["market"], event["symbol"])
    row = db.get(DataCollectionIssue, ident)
    if event["code"] is None:
        if row is not None and row.status == "active":
            row.status = "recovered"
            row.message = event["message"]
            row.updated_at = now
            row.recovered_at = now
        return
    if row is None:
        row = DataCollectionIssue(
            id=ident, source=event["source"], market=event["market"], symbol=event["symbol"],
            status="active", code=event["code"], message=event["message"], episode=1,
            failure_count=0, first_seen_at=now, updated_at=now,
        )
        db.add(row)
    elif row.status != "active":
        row.episode += 1
        row.failure_count = 0
        row.first_seen_at = now
    row.status = "active"
    row.code = event["code"]
    row.message = event["message"]
    row.failure_count += 1
    row.updated_at = now
    row.recovered_at = None
    db.flush()


def flush_events() -> None:
    with _lock:
        events = list(_pending)
        _pending.clear()
    if not events:
        return
    try:
        with SessionLocal() as db:
            for event in events:
                _apply(db, event, _utcnow())
            db.commit()
    except Exception:
        with _lock:
            for event in reversed(events):
                _pending.appendleft(event)
        logger.warning("data health persistence failed; queued for retry")


def _observe(db: Session, source: str, market: str, symbol: str, problem: str | None, now: datetime, code: str = "stale") -> None:
    _apply(db, {
        "source": source, "market": market, "symbol": symbol,
        "code": code if problem else None,
        "message": _safe_message(problem or "已确认数据恢复完整"),
    }, now)


def _deadline_session(market: str, now: datetime) -> datetime | None:
    from app.services.trading_sessions import completed_session

    stamp = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
    delayed = stamp - timedelta(minutes=get_settings().data_monitor_close_grace_minutes)
    return completed_session(market, delayed)


def check_stored_data(now: datetime | None = None) -> None:
    from app.services.bars import bar_key
    from app.services.position_scope import position_symbols
    from app.services.price_history import uses_market_store
    from app.services.market_bars import store_key

    stamp = now or datetime.now(timezone.utc)
    instant = stamp.astimezone(timezone.utc).replace(tzinfo=None) if stamp.tzinfo else stamp
    with SessionLocal() as db:
        symbols = position_symbols(db, get_settings().default_portfolio_id, include_closed=True)
        stocks = {
            (row.market, row.symbol): row for row in db.query(MarketSymbol).all()
        }
        latest_market = dict(db.execute(select(MarketBar.symbol_id, func.max(MarketBar.bar_date)).group_by(MarketBar.symbol_id)).all()) if stocks else {}
        daily_keys = [bar_key(symbol) for symbol in symbols if not uses_market_store(symbol)]
        latest_daily = dict(db.execute(select(DailyBar.symbol, func.max(DailyBar.bar_date)).where(DailyBar.symbol.in_(daily_keys)).group_by(DailyBar.symbol)).all()) if daily_keys else {}
        deadlines = {market: _deadline_session(market, stamp) for market in {market_of(symbol) for symbol in symbols} | {row.market for row in stocks.values()}}
        for market, day in deadlines.items():
            if day is None:
                _observe(db, "monitor", market, "", "交易日历不可用，无法判断日线是否过期", instant, "calendar")
                continue
            _observe(db, "monitor", market, "", None, instant)
            market_stocks = [row for row in stocks.values() if row.market == market]
            if market_stocks:
                counts = db.execute(
                    select(MarketBar.bar_date, func.count()).join(MarketSymbol, MarketBar.symbol_id == MarketSymbol.id)
                    .where(MarketSymbol.market == market, MarketBar.bar_date <= day, MarketBar.bar_date >= day - timedelta(days=30))
                    .group_by(MarketBar.bar_date)
                ).all()
                by_day = dict(counts)
                baseline = max(by_day.values(), default=0)
                current = by_day.get(day, 0)
                problem = None
                if not current:
                    last = max(by_day).isoformat() if by_day else "无最近日线"
                    problem = f"全市场应覆盖 {day}，实际最新 {last}；未把盘中日线当作已收盘数据"
                elif baseline and current < baseline * 0.9:
                    problem = f"{day} 全市场仅 {current} 只，最近30日最多 {baseline} 只，覆盖不足90%"
                _observe(db, "market_daily", market, "", problem, instant)
        for symbol in symbols:
            market = market_of(symbol)
            day = deadlines.get(market)
            if day is None:
                continue
            stock = stocks.get((market, store_key(market, symbol))) if uses_market_store(symbol) else None
            last = latest_market.get(stock.id) if stock else latest_daily.get(bar_key(symbol)) if not uses_market_store(symbol) else None
            problem = f"应覆盖 {day} 的已收盘日线，实际最新 {last or '无数据'}" if last is None or last < day else None
            _observe(db, "daily_bars", market, symbol, problem, instant)
        held = set(position_symbols(db, get_settings().default_portfolio_id, include_closed=False))
        for row in db.query(IndicatorTrendCache).filter(IndicatorTrendCache.error_count > 0).all():
            if row.symbol in held and row.last_error:
                _observe(db, "indicators", market_of(row.symbol), row.symbol, row.last_error, instant, "collection_failed")
        for row in db.query(DataCollectionIssue).filter(DataCollectionIssue.status == "active", DataCollectionIssue.symbol != "").all():
            eligible = held if row.source in {"quotes", "indicators"} else set(symbols)
            if row.symbol not in eligible:
                _apply(db, {"source": row.source, "market": row.market, "symbol": row.symbol, "code": None, "message": "标的已不在对应监控范围，停止监控"}, instant)
        db.commit()


def observe_quotes(symbols: list[str], fetched: dict) -> None:
    if not _accepting.is_set():
        return
    from app.services.trading_sessions import unfinished_session

    for symbol in symbols:
        market = market_of(symbol)
        try:
            price = float((fetched.get(symbol) or {}).get("price"))
            valid = math.isfinite(price) and price > 0
        except (TypeError, ValueError):
            valid = False
        if valid:
            report_success("quotes", market, symbol)
        elif unfinished_session(market) is not None:
            report_failure("quotes", market, symbol, code="missing_quote", message="行情源及备用源均未返回有效价格；页面可能仍显示旧缓存")


def _signature(row: DataCollectionIssue) -> str:
    return hashlib.sha256(f"{row.status}|{row.episode}|{row.code}|{row.message}".encode()).hexdigest()


def notify_pending() -> None:
    if not dingtalk.configured():
        return
    threshold = get_settings().data_monitor_failure_threshold
    with SessionLocal() as db:
        rows = db.query(DataCollectionIssue).order_by(DataCollectionIssue.updated_at.asc()).all()
        for status in ("active", "recovered"):
            pending = [row for row in rows if row.market != "us" and row.status == status and row.notified_signature != _signature(row) and (
                row.failure_count >= threshold if status == "active" else row.notified_status == "active" and row.notified_episode == row.episode
            )][:20]
            if not pending:
                continue
            title = "股票账本 · 数据获取异常" if status == "active" else "股票账本 · 数据获取恢复"
            entries = []
            snapshots = []
            for row in pending:
                subject = f"{MARKET_LABELS.get(row.market, row.market)} / {SOURCE_LABELS.get(row.source, row.source)} {row.symbol}".strip()
                entries.append(f"- **{subject}**：{row.message}")
                snapshots.append((row.id, _signature(row), row.episode))
            entries.append("\n同一异常不重复推送；失败发送会重试。详细状态见页面顶部。")
            if not dingtalk.send_markdown(title, "\n\n".join(entries)):
                continue
            db.expire_all()
            for ident, signature, episode in snapshots:
                row = db.get(DataCollectionIssue, ident)
                if row is not None:
                    row.notified_signature = signature
                    row.notified_status = status
                    row.notified_episode = episode
            db.commit()


def health_payload(db: Session) -> dict:
    cutoff = _utcnow() - timedelta(minutes=10)
    active_count = db.query(DataCollectionIssue).filter(DataCollectionIssue.status == "active").count()
    rows = db.query(DataCollectionIssue).filter(or_(DataCollectionIssue.status == "active", DataCollectionIssue.recovered_at >= cutoff)).order_by(
        (DataCollectionIssue.status == "active").desc(), DataCollectionIssue.updated_at.desc(),
    ).limit(50).all()
    def public_time(value):
        return value.replace(tzinfo=timezone.utc) if value else None
    return {
        "enabled": get_settings().data_monitor_enabled,
        "running": bool(_thread and _thread.is_alive()),
        "dingtalk_configured": dingtalk.configured(),
        "checked_at": public_time(_checked_at),
        "active_count": active_count,
        "items": [{
            "id": row.id, "source": row.source, "source_label": SOURCE_LABELS.get(row.source, row.source),
            "market": row.market, "symbol": row.symbol, "status": row.status, "message": row.message,
            "failure_count": row.failure_count, "first_seen_at": public_time(row.first_seen_at),
            "updated_at": public_time(row.updated_at), "recovered_at": public_time(row.recovered_at),
        } for row in rows],
    }


def _loop() -> None:
    global _checked_at
    next_check = 0.0
    next_notify = 0.0
    interval = get_settings().data_monitor_seconds
    while not _stop.is_set():
        _wake.clear()
        try:
            flush_events()
            if time.monotonic() >= next_check:
                check_stored_data()
                _checked_at = _utcnow()
                next_check = time.monotonic() + interval
            if time.monotonic() >= next_notify:
                notify_pending()
                next_notify = time.monotonic() + interval
        except Exception as exc:
            logger.warning("data health cycle failed: %s", type(exc).__name__)
        _wake.wait(1 if _pending else max(1, min(next_check, next_notify) - time.monotonic()))
    flush_events()


def start_data_monitor() -> None:
    global _thread
    if not get_settings().data_monitor_enabled or (_thread and _thread.is_alive()):
        return
    _stop.clear()
    _accepting.set()
    _thread = threading.Thread(target=_loop, daemon=True, name="data-health-monitor")
    _thread.start()


def stop_data_monitor() -> None:
    _accepting.clear()
    _stop.set()
    _wake.set()
