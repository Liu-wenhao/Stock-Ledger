from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field


class DividendPendingItem(BaseModel):
    key: str
    symbol: str
    name: str = ""
    kind: Literal["cash", "bonus"]
    entitlement_date: str | None = None
    ex_date: str | None = None
    pay_date: str | None = None
    eligible_qty: float | None = None
    per_share: float | None = None
    cash_amount: float | None = None
    bonus_qty: float | None = None
    status: Literal["ready", "waiting", "booked", "unverified"]
    bookable: bool
    message: str = ""


class DividendBookItem(BaseModel):
    key: str
    cash_amount: Decimal | None = Field(default=None)


class DividendBookRequest(BaseModel):
    items: list[DividendBookItem]


class DividendBookResult(BaseModel):
    booked: list[str]
    skipped: list[dict]
