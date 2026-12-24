from __future__ import annotations

from datetime import date, datetime
from zoneinfo import ZoneInfo

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.entities import Trade
from app.services.ledger import PortfolioState, PositionState, ZERO, apply_trade, trade_us_session_date
from app.services.market_scope import market_of


def _trade_date(symbol: str, closing_time: datetime) -> date:
    if market_of(symbol) == "us":
        return trade_us_session_date(closing_time)
    if closing_time.tzinfo is not None:
        closing_time = closing_time.astimezone(ZoneInfo("Asia/Shanghai"))
    return closing_time.date()


def attach_trade_history(db: Session, portfolio_id: int, payload: dict) -> dict:
    points = [dict(point) for point in payload.get("points") or []]
    result = {**payload, "points": points}
    if not points:
        return result
    symbol = payload["symbol"].strip().upper()
    trades = (
        db.query(Trade)
        .filter(
            Trade.portfolio_id == portfolio_id,
            func.upper(Trade.symbol) == symbol,
            Trade.side.in_(["Buy", "Sell", "Dividend", "Bonus"]),
        )
        .order_by(Trade.closing_time.asc(), Trade.id.asc())
        .all()
    )
    dated_trades = [(_trade_date(symbol, trade.closing_time), trade) for trade in trades]
    dated_trades.sort(key=lambda item: (item[0], item[1].closing_time, item[1].id))
    state = PortfolioState()
    trade_index = 0
    for point in sorted(points, key=lambda item: item["date"]):
        point_date = date.fromisoformat(point["date"][:10])
        point["trades"] = []
        while trade_index < len(dated_trades) and dated_trades[trade_index][0] <= point_date:
            trade_date, trade = dated_trades[trade_index]
            apply_trade(state, trade)
            if trade_date == point_date:
                point["trades"].append({
                    "id": trade.id,
                    "side": trade.side,
                    "qty": float(trade.qty),
                    "fill_price": float(trade.fill_price),
                    "commission": float(trade.commission),
                    "closing_time": trade.closing_time,
                    "notes": trade.notes,
                })
            trade_index += 1
        position = state.positions.get(symbol, PositionState())
        point["position_qty"] = float(position.quantity)
        point["position_avg_cost"] = (
            float((position.cost_basis - position.realized_pnl) / position.quantity)
            if position.quantity > ZERO else None
        )
    return result
