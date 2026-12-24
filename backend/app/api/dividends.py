from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.schemas.dividends import DividendBookRequest, DividendBookResult, DividendPendingItem
from app.services.dividends import book_dividends, pending_dividends
from app.services.market_scope import current_market

router = APIRouter(prefix="/api/dividends", tags=["dividends"])


@router.get("/pending", response_model=list[DividendPendingItem])
def list_pending(
    market: str | None = Query(None),
    db: Session = Depends(get_db),
):
    chosen = market if market in {"us", "cn", "hk"} else current_market()
    return pending_dividends(db, market=chosen)


@router.post("/book", response_model=DividendBookResult)
def book_selected(payload: DividendBookRequest, db: Session = Depends(get_db)):
    return book_dividends(db, [item.model_dump() for item in payload.items])
