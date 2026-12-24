from __future__ import annotations

from sqlalchemy.orm import Session

from app.models.entities import Trade
from app.services.ledger import replay
from app.services.market_scope import market_of

# Delisted instruments stay in Trade history and realized P&L, but are excluded
# from active research, strategy candidates, backtesting, and daily archiving.
DELISTED_TICKERS = frozenset({"RKLZ"})


def is_delisted(symbol: str) -> bool:
    ticker = (symbol or "").split(":")[-1].strip().upper()
    return ticker in DELISTED_TICKERS


def position_symbols(
    db: Session, portfolio_id: int, market: str | None = None, *, include_closed: bool = True
) -> list[str]:
    """Symbols with an open position or a completed liquidation cycle."""
    trades = db.query(Trade).filter(Trade.portfolio_id == portfolio_id).all()
    if market is not None:
        trades = [trade for trade in trades if market_of(trade.symbol) == market]
    state = replay(trades)
    return sorted(
        symbol
        for symbol, position in state.positions.items()
        if market_of(symbol) in {"us", "cn", "hk"}
        and not is_delisted(symbol)
        and (position.quantity > 0 or (include_closed and position.closed_cycles))
    )
