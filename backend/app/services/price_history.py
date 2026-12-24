from __future__ import annotations

from collections import defaultdict
from datetime import date
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.entities import DailyBar, MarketBar, MarketSymbol
from app.services import market_bars
from app.services.market_scope import market_of
from app.services.symbols import split_symbol

_US_ETF_TICKERS = frozenset({"SOXX", "EWT", "CRCA", "CRCD", "NASA", "OKLS", "RKLZ", "SSG", "TSLQ"})


def uses_market_store(symbol: str) -> bool:
    """Ordinary CN/US shares use market_bar; other products keep daily_bar."""
    from app.services.review import _CORE_TICKERS
    from app.services.signals import LEVERAGE, is_etf

    ticker = split_symbol(symbol)[1]
    return market_of(symbol) in {"cn", "us"} and not (
        is_etf(symbol) or ticker in _CORE_TICKERS or ticker in LEVERAGE or ticker in _US_ETF_TICKERS
    )


def history_through(symbol: str) -> date:
    from app.services.bars import frozen_through, hk_frozen

    market = market_of(symbol)
    return market_bars.last_session(market) if market in {"cn", "us"} else hk_frozen() if market == "hk" else frozen_through()


def load_history_bars(
    db: Session, symbol: str, *, end: date | None = None, fetch_missing: bool = True,
) -> list[dict]:
    through = history_through(symbol)
    if end is not None:
        through = min(through, end)
    if uses_market_store(symbol):
        bars = market_bars.load_market_bars(db, symbol, end=end)
        if not bars:
            raise ValueError(f"全市场数据库中没有 {symbol} 的已收盘日线，请先回填数据")
        if not fetch_missing and bars[-1]["d"] < through.isoformat():
            from app.services.bar_archive import request_bar_archive

            request_bar_archive(symbol, through)
        return bars
    from app.services.bars import _read_stored, bar_key, load_symbol_bars

    if not fetch_missing:
        bars = [bar for bar in _read_stored(db, bar_key(symbol)) if bar["d"] <= through.isoformat()]
        if not bars or bars[-1]["d"] < through.isoformat():
            from app.services.bar_archive import request_bar_archive

            request_bar_archive(symbol, through)
        return bars
    return load_symbol_bars(db, symbol)


def load_history_closes(
    db: Session, symbols: list[str], start: date, end: date | None = None,
) -> dict[str, dict[str, Decimal]]:
    """Batch-read completed closes without fetching or changing the stored history."""
    from app.services.bars import bar_key

    result = {symbol: {} for symbol in symbols}
    market_keys: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    daily_keys: dict[str, list[str]] = defaultdict(list)
    completed: dict[str, date] = {}
    for symbol in result:
        market = market_of(symbol)
        if market not in completed:
            completed[market] = history_through(symbol)
        if uses_market_store(symbol):
            market_keys[market][market_bars.store_key(market, symbol)].append(symbol)
        else:
            daily_keys[bar_key(symbol)].append(symbol)

    for market, keys in market_keys.items():
        through = min(end, completed[market]) if end is not None else completed[market]
        rows = db.execute(
            select(MarketSymbol.symbol, MarketBar.bar_date, MarketBar.close)
            .join(MarketBar, MarketBar.symbol_id == MarketSymbol.id)
            .where(
                MarketSymbol.market == market, MarketSymbol.symbol.in_(keys),
                MarketBar.bar_date >= start, MarketBar.bar_date <= through,
            )
        ).all()
        for key, day, close in rows:
            if close > 0:
                for symbol in keys[key]:
                    result[symbol][day.isoformat()] = close

    if daily_keys:
        through = max(min(end, day) if end is not None else day for day in completed.values())
        rows = db.execute(
            select(DailyBar.symbol, DailyBar.bar_date, DailyBar.close)
            .where(DailyBar.symbol.in_(daily_keys), DailyBar.bar_date >= start, DailyBar.bar_date <= through)
        ).all()
        for key, day, close in rows:
            if close > 0:
                for symbol in daily_keys[key]:
                    if day <= completed[market_of(symbol)]:
                        result[symbol][day.isoformat()] = close
    return result


def unfinished_session(symbol: str, *, through: date | None = None) -> date | None:
    """Keep the current unfinished cash-session bar, including the CN lunch break."""
    from app.services.bars import _local_now, hk_frozen
    from app.services.trading_sessions import unfinished_session as current_session

    market = market_of(symbol)
    if market not in {"cn", "us", "hk"}:
        return None
    completed = through or (hk_frozen() if market == "hk" else market_bars.last_session(market))
    zone = {"cn": "Asia/Shanghai", "hk": "Asia/Hong_Kong", "us": "America/New_York"}[market]
    session = current_session(market, _local_now(zone, None))
    return session if session is not None and session > completed else None


def history_version(db: Session, symbol: str) -> str | None:
    market = market_of(symbol)
    if market not in {"cn", "us", "hk"}:
        return None
    if uses_market_store(symbol):
        source = "market_bar"
        through = market_bars.last_session(market)
        metadata = market_bars.data_version(db, market, [symbol])
    else:
        from app.services.bars import bar_key, cn_frozen, frozen_through, hk_frozen

        source = "daily_bar"
        through = cn_frozen() if market == "cn" else hk_frozen() if market == "hk" else frozen_through()
        metadata = str(
            db.query(func.count(DailyBar.id), func.max(DailyBar.id), func.max(DailyBar.bar_date))
            .filter(DailyBar.symbol == bar_key(symbol), DailyBar.bar_date <= through)
            .one()
        )
    live = unfinished_session(symbol, through=through)
    return f"{source}:v1:{market}:{through}:{live or ''}:{metadata}"
