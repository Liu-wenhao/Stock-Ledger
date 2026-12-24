from __future__ import annotations

import logging
import threading
import time
from datetime import date, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.database import SessionLocal
from app.models.entities import DailyBar, MarketBar, MarketSymbol
from app.services.bars import bar_key, load_symbol_bars
from app.services.market_scope import market_of
from app.services.position_scope import position_symbols
from app.services.price_history import uses_market_store
from app.services.trading_sessions import completed_session

logger = logging.getLogger(__name__)
_RETRY_SECONDS = 600
_retry_at: dict[tuple[str, date], float] = {}
_stop = threading.Event()
_wake = threading.Event()
_thread: threading.Thread | None = None


def request_bar_archive(symbol: str, through: date) -> bool:
    """Wake the archive loop for any held-symbol history gap, including market_bar names."""
    if time.monotonic() < _retry_at.get((symbol, through), 0):
        return False
    _wake.set()
    return True


def _stored_through(db: Session, key: str, through: date) -> date | None:
    return (
        db.query(func.max(DailyBar.bar_date))
        .filter(DailyBar.symbol == key, DailyBar.bar_date <= through)
        .scalar()
    )


def _market_stored_through(db: Session, market: str, symbol: str, through: date) -> date | None:
    from app.services import market_bars

    key = market_bars.store_key(market, symbol)
    return db.execute(
        select(func.max(MarketBar.bar_date))
        .join(MarketSymbol, MarketBar.symbol_id == MarketSymbol.id)
        .where(
            MarketSymbol.market == market,
            MarketSymbol.symbol == key,
            MarketBar.bar_date <= through,
        )
    ).scalar()


def archive_completed_position_bars(now: datetime | None = None) -> int:
    """Persist completed bars for held and liquidated positions without alerts.

    Legacy daily_bar names are fetched one by one. Ordinary CN/US shares live in
    market_bar and are refreshed when the close-capture append lags behind.
    """
    from app.services import market_bars

    db = SessionLocal()
    archived = 0
    try:
        symbols = position_symbols(db, get_settings().default_portfolio_id, include_closed=True)
        dates: dict[str, date | None] = {}
        legacy: dict[tuple[str, date], str] = {}
        market_gaps: dict[str, list[str]] = {}
        active_keys: set[tuple[str, date]] = set()
        for symbol in symbols:
            market = market_of(symbol)
            if market not in dates:
                dates[market] = completed_session(market, now)
            through = dates[market]
            if through is None:
                continue
            active_keys.add((symbol, through))
            if uses_market_store(symbol):
                stored = _market_stored_through(db, market, symbol, through)
                if stored is None or stored < through:
                    market_gaps.setdefault(market, []).append(symbol)
                continue
            legacy[(symbol, through)] = bar_key(symbol)
        for retry_key in list(_retry_at):
            if retry_key not in active_keys:
                _retry_at.pop(retry_key)

        for (symbol, through), key in legacy.items():
            if _stop.is_set():
                break
            stored = _stored_through(db, key, through)
            if stored is not None and stored >= through:
                _retry_at.pop((symbol, through), None)
                continue
            if time.monotonic() < _retry_at.get((symbol, through), 0):
                continue
            try:
                load_symbol_bars(db, symbol, frozen=through)
                stored = _stored_through(db, key, through)
                if stored is None or stored < through:
                    _retry_at[(symbol, through)] = time.monotonic() + _RETRY_SECONDS
                    logger.warning("daily archive waiting for %s through %s", symbol, through)
                    continue
                _retry_at.pop((symbol, through), None)
                archived += 1
            except Exception:
                db.rollback()
                _retry_at[(symbol, through)] = time.monotonic() + _RETRY_SECONDS
                logger.exception("daily archive failed for %s through %s", symbol, through)

        for market, names in market_gaps.items():
            if _stop.is_set():
                break
            through = dates[market]
            if through is None:
                continue
            due = [
                symbol
                for symbol in names
                if time.monotonic() >= _retry_at.get((symbol, through), 0)
            ]
            if not due:
                continue
            try:
                market_bars.refresh_symbols(db, market, due, years=1, workers=2)
                for symbol in due:
                    stored = _market_stored_through(db, market, symbol, through)
                    if stored is None or stored < through:
                        _retry_at[(symbol, through)] = time.monotonic() + _RETRY_SECONDS
                        logger.warning("market archive waiting for %s through %s", symbol, through)
                        continue
                    _retry_at.pop((symbol, through), None)
                    archived += 1
            except Exception:
                db.rollback()
                for symbol in due:
                    _retry_at[(symbol, through)] = time.monotonic() + _RETRY_SECONDS
                logger.exception("market archive failed for %s (%s names)", market, len(due))
    finally:
        db.close()
    return archived


def _loop() -> None:
    while not _stop.is_set():
        started = time.monotonic()
        try:
            archived = archive_completed_position_bars()
            if archived:
                logger.info("daily archive refreshed %s position symbols", archived)
        except Exception:
            logger.exception("position daily archive failed")
        _wake.wait(max(1, 60 - (time.monotonic() - started)))
        _wake.clear()


def start_bar_archive() -> None:
    global _thread

    if _thread and _thread.is_alive():
        return
    _stop.clear()
    _wake.clear()
    _thread = threading.Thread(target=_loop, daemon=True, name="position-bar-archive")
    _thread.start()
    logger.warning("position daily archive started")


def stop_bar_archive() -> None:
    _stop.set()
    _wake.set()
