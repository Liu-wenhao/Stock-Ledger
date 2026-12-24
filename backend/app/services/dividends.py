"""Find cash dividends and bonus shares, then book only after confirmation.

A-share eligibility is the close of the record date. US eligibility is the close
of the session before the ex-dividend date. Cash is booked on the pay date.
Bonus shares increase quantity and leave cash and total cost unchanged.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from html.parser import HTMLParser
import logging
import re
import threading
import time
from typing import Any, Callable
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models.entities import DailyNav, SymbolMeta, Trade
from app.services.ledger import apply_trade, load_trades, trade_us_session_date
from app.services.market_scope import current_market, market_of
from app.services.symbols import listed_ticker, split_symbol
from app.services.trading_sessions import _calendar

logger = logging.getLogger(__name__)
settings = get_settings()

ZERO = Decimal("0")
QTY_STEP = Decimal("0.000001")
CASH_STEP = Decimal("0.000001")
AMOUNT_MATCH = Decimal("0.01")
_CACHE_TTL = 600
_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/138.0 Safari/537.36"
)
_IMPLEMENTED = {"实施", "实施分配", "实施方案"}
_MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}

_feed_lock = threading.Lock()
_feed_cache: dict[str, tuple[float, list["CorporateAction"] | Exception]] = {}


@dataclass
class CorporateAction:
    symbol: str
    kind: str
    ex_date: date | None
    entitlement_date: date | None
    pay_date: date | None
    per_share: Decimal | None = None
    bonus_ratio: Decimal | None = None
    source: str = ""
    unverified_reason: str = ""


@dataclass
class FeedResult:
    symbol: str
    actions: list[CorporateAction] = field(default_factory=list)
    error: str = ""


def _dec(value: Any) -> Decimal | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text or text.lower() in {"nan", "nat", "none", "-", "--", "n/a"}:
        return None
    text = text.replace(",", "").replace("$", "").replace("元", "")
    try:
        number = Decimal(text)
    except (InvalidOperation, ValueError):
        return None
    if number.is_nan():
        return None
    return number


def _parse_date(value: Any) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if not text or text.lower() in {"nan", "nat", "none", "-", "--", "n/a"}:
        return None
    text = text.replace("年", "-").replace("月", "-").replace("日", "")
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%m/%d/%Y", "%m/%d/%y"):
        try:
            return datetime.strptime(text[:10] if fmt.startswith("%Y") else text, fmt).date()
        except ValueError:
            continue
    match = re.match(r"([A-Za-z]{3})\s+(\d{1,2}),\s+(\d{4})", text)
    if match:
        month = _MONTHS.get(match.group(1).lower())
        if month:
            return date(int(match.group(3)), month, int(match.group(2)))
    if len(text) >= 10:
        try:
            return date.fromisoformat(text[:10])
        except ValueError:
            return None
    return None


def previous_session(market: str, day: date) -> date:
    try:
        calendar = _calendar(market)
        stamp = day.isoformat()
        if calendar.is_session(stamp):
            return calendar.previous_session(stamp).date()
        session = calendar.date_to_session(stamp, direction="previous")
        if session.date() >= day:
            return calendar.previous_session(session).date()
        return session.date()
    except Exception:
        cursor = day - timedelta(days=1)
        while cursor.weekday() >= 5:
            cursor -= timedelta(days=1)
        return cursor


def trade_session_date(symbol: str, closing_time: datetime) -> date:
    if market_of(symbol) == "us":
        return trade_us_session_date(closing_time)
    if closing_time.tzinfo is not None:
        closing_time = closing_time.astimezone(ZoneInfo("Asia/Shanghai"))
    return closing_time.date()


def eligible_quantity(trades: list[Trade], symbol: str, entitlement: date) -> Decimal:
    """Shares held at the close of the entitlement session."""
    state_qty = ZERO
    wanted = symbol.strip().upper()
    ordered = sorted(
        (trade for trade in trades if (trade.symbol or "").strip().upper() == wanted),
        key=lambda trade: (trade.closing_time, trade.id or 0),
    )
    from app.services.ledger import PortfolioState

    book = PortfolioState()
    for trade in ordered:
        if trade_session_date(wanted, trade.closing_time) > entitlement:
            break
        apply_trade(book, trade)
        position = book.positions.get(wanted)
        state_qty = position.quantity if position else ZERO
    return state_qty


def _cn_code(symbol: str) -> str | None:
    _, ticker = split_symbol(symbol)
    if ticker and ticker.isdigit() and len(ticker) == 6:
        return ticker
    return None


def _is_cn_fund(code: str) -> bool:
    return code.startswith(("15", "16", "50", "51", "56", "58"))


def _request(url: str, *, referer: str | None = None, cn: bool = False) -> str:
    import requests

    headers = {"User-Agent": _USER_AGENT, "Accept": "text/html,application/json"}
    if referer:
        headers["Referer"] = referer
    proxies = {"http": None, "https": None} if cn else None
    response = requests.get(url, headers=headers, timeout=12, proxies=proxies)
    if cn and response.status_code == 514:
        time.sleep(2)
        response = requests.get(url, headers=headers, timeout=12, proxies=proxies)
    response.raise_for_status()
    response.encoding = response.apparent_encoding or "utf-8"
    return response.text


def _cninfo_actions(symbol: str, code: str) -> list[CorporateAction]:
    import akshare as ak

    frame = ak.stock_dividend_cninfo(symbol=code)
    if frame is None or frame.empty:
        return []
    columns = list(frame.columns)
    actions: list[CorporateAction] = []
    for row in frame.itertuples(index=False):
        values = dict(zip(columns, row))
        kind_text = str(values.get("分红类型") or "")
        if "预" in kind_text and "实施" not in kind_text:
            continue
        record = _parse_date(values.get("股权登记日"))
        ex_date = _parse_date(values.get("除权日"))
        pay_date = _parse_date(values.get("派息日"))
        share_date = _parse_date(values.get("股份到账日")) or ex_date
        cash_per_ten = _dec(values.get("派息比例")) or ZERO
        bonus_per_ten = (_dec(values.get("送股比例")) or ZERO) + (_dec(values.get("转增比例")) or ZERO)
        if record is None:
            continue
        if cash_per_ten > ZERO:
            reason = "" if pay_date else "缺少派息日"
            actions.append(
                CorporateAction(
                    symbol=symbol,
                    kind="cash",
                    ex_date=ex_date,
                    entitlement_date=record,
                    pay_date=pay_date,
                    per_share=(cash_per_ten / Decimal("10")).quantize(CASH_STEP),
                    source="cninfo",
                    unverified_reason=reason,
                )
            )
        if bonus_per_ten > ZERO:
            reason = "" if share_date else "缺少股份到账日"
            actions.append(
                CorporateAction(
                    symbol=symbol,
                    kind="bonus",
                    ex_date=ex_date,
                    entitlement_date=record,
                    pay_date=share_date,
                    bonus_ratio=(bonus_per_ten / Decimal("10")).quantize(QTY_STEP),
                    source="cninfo",
                    unverified_reason=reason,
                )
            )
    return actions


def _eastmoney_stock_actions(symbol: str, code: str) -> list[CorporateAction]:
    import requests

    response = requests.get(
        "https://datacenter-web.eastmoney.com/api/data/v1/get",
        params={
            "reportName": "RPT_SHAREBONUS_DET",
            "columns": "ALL",
            "filter": f'(SECURITY_CODE="{code}")',
            "pageNumber": "1",
            "pageSize": "50",
            "sortColumns": "EX_DIVIDEND_DATE",
            "sortTypes": "-1",
            "source": "WEB",
            "client": "WEB",
        },
        headers={"User-Agent": _USER_AGENT, "Referer": "https://data.eastmoney.com/"},
        timeout=20,
        proxies={"http": None, "https": None},
    )
    response.raise_for_status()
    payload = response.json()
    if payload.get("code") == 9201:
        return []
    if payload.get("success") is False:
        raise RuntimeError(payload.get("message") or "eastmoney dividend query failed")
    rows = ((payload.get("result") or {}).get("data")) or []
    actions: list[CorporateAction] = []
    for row in rows:
        progress = str(row.get("ASSIGN_PROGRESS") or "")
        if progress and progress not in _IMPLEMENTED and "实施" not in progress:
            continue
        record = _parse_date(row.get("EQUITY_RECORD_DATE"))
        ex_date = _parse_date(row.get("EX_DIVIDEND_DATE"))
        pay_date = _parse_date(row.get("PAY_DATE"))
        cash_per_ten = _dec(row.get("PRETAX_BONUS_RMB")) or ZERO
        transfer = _dec(row.get("TRANSFER_RATIO"))
        if transfer is None:
            transfer = _dec(row.get("IT_RATIO")) or ZERO
        bonus_per_ten = (_dec(row.get("BONUS_RATIO")) or ZERO) + transfer
        if record is None:
            continue
        if cash_per_ten > ZERO:
            actions.append(
                CorporateAction(
                    symbol=symbol,
                    kind="cash",
                    ex_date=ex_date,
                    entitlement_date=record,
                    pay_date=pay_date,
                    per_share=(cash_per_ten / Decimal("10")).quantize(CASH_STEP),
                    source="eastmoney",
                    unverified_reason="" if pay_date else "缺少派息日",
                )
            )
        if bonus_per_ten > ZERO:
            share_date = ex_date
            actions.append(
                CorporateAction(
                    symbol=symbol,
                    kind="bonus",
                    ex_date=ex_date,
                    entitlement_date=record,
                    pay_date=share_date,
                    bonus_ratio=(bonus_per_ten / Decimal("10")).quantize(QTY_STEP),
                    source="eastmoney",
                    unverified_reason="" if share_date else "缺少除权日",
                )
            )
    return actions


class _TableParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.tables: list[list[list[str]]] = []
        self._table: list[list[str]] | None = None
        self._row: list[str] | None = None
        self._cell: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "table":
            self._table = []
        elif tag == "tr" and self._table is not None:
            self._row = []
        elif tag in {"td", "th"} and self._row is not None:
            self._cell = []

    def handle_endtag(self, tag: str) -> None:
        if tag in {"td", "th"} and self._cell is not None and self._row is not None:
            self._row.append(re.sub(r"\s+", " ", "".join(self._cell)).strip())
            self._cell = None
        elif tag == "tr" and self._row is not None and self._table is not None:
            if any(self._row):
                self._table.append(self._row)
            self._row = None
        elif tag == "table" and self._table is not None:
            self.tables.append(self._table)
            self._table = None

    def handle_data(self, data: str) -> None:
        if self._cell is not None:
            self._cell.append(data)


def _fund_actions(symbol: str, code: str) -> list[CorporateAction]:
    time.sleep(0.35)
    html = _request(
        f"https://fundf10.eastmoney.com/fhsp_{code}.html",
        referer="https://fundf10.eastmoney.com/",
        cn=True,
    )
    if "暂无分红信息" in html:
        return []
    parser = _TableParser()
    parser.feed(html)
    actions: list[CorporateAction] = []
    for table in parser.tables:
        header = "".join(table[0]) if table else ""
        if "权益登记日" not in header or "每10份" not in header:
            continue
        for row in table[1:]:
            if len(row) < 5:
                continue
            record = _parse_date(row[1])
            ex_date = _parse_date(row[2])
            pay_date = _parse_date(row[4])
            match = re.search(r"([0-9]+(?:\.[0-9]+)?)", row[3].replace(",", ""))
            cash_per_ten = _dec(match.group(1) if match else None) or ZERO
            if record is None or cash_per_ten <= ZERO:
                continue
            actions.append(
                CorporateAction(
                    symbol=symbol,
                    kind="cash",
                    ex_date=ex_date,
                    entitlement_date=record,
                    pay_date=pay_date,
                    per_share=(cash_per_ten / Decimal("10")).quantize(CASH_STEP),
                    source="eastmoney-fund",
                    unverified_reason="" if pay_date else "缺少派息日",
                )
            )
    if not actions and "权益登记日" not in html:
        raise RuntimeError("fund dividend page missing table")
    return actions


def fetch_cn_actions(symbol: str) -> list[CorporateAction]:
    code = _cn_code(symbol)
    if not code:
        raise RuntimeError("not an A-share code")
    if _is_cn_fund(code):
        return _fund_actions(symbol, code)
    try:
        return _cninfo_actions(symbol, code)
    except Exception as exc:
        logger.warning("cninfo dividend lookup failed for %s: %s", symbol, exc)
        return _eastmoney_stock_actions(symbol, code)


def _parse_us_amount(text: str) -> Decimal | None:
    match = re.search(r"([0-9]+(?:\.[0-9]+)?)", (text or "").replace(",", ""))
    return _dec(match.group(1) if match else None)


def _stockanalysis_actions(symbol: str, ticker: str) -> list[CorporateAction]:
    last_error: Exception | None = None
    pages = [
        f"https://stockanalysis.com/stocks/{ticker.lower()}/dividend/",
        f"https://stockanalysis.com/etf/{ticker.lower()}/dividend/",
    ]
    html = ""
    for url in pages:
        try:
            html = _request(url)
            break
        except Exception as exc:
            last_error = exc
            status = getattr(getattr(exc, "response", None), "status_code", None)
            if status == 404:
                continue
            raise
    if not html:
        raise last_error or RuntimeError("stockanalysis dividend page missing")
    lowered = html.lower()
    if "does not pay" in lowered or "has not paid" in lowered:
        return []
    parser = _TableParser()
    parser.feed(html)
    actions: list[CorporateAction] = []
    for table in parser.tables:
        header = [cell.lower() for cell in (table[0] if table else [])]
        joined = " ".join(header)
        if "record" not in joined or "pay" not in joined:
            continue
        for row in table[1:]:
            if len(row) < 4:
                continue
            ex_date = _parse_date(row[0])
            amount = _parse_us_amount(row[1])
            record = _parse_date(row[2])
            pay_date = _parse_date(row[3])
            if ex_date is None or amount is None or amount <= ZERO:
                continue
            entitlement = previous_session("us", ex_date)
            reason = ""
            if pay_date is None:
                reason = "缺少派息日"
            actions.append(
                CorporateAction(
                    symbol=symbol,
                    kind="cash",
                    ex_date=ex_date,
                    entitlement_date=entitlement,
                    pay_date=pay_date,
                    per_share=amount.quantize(CASH_STEP),
                    source="stockanalysis",
                    unverified_reason=reason,
                )
            )
            if record and record != ex_date:
                # Eligibility still follows the session before the ex-date.
                pass
    if not actions and "dividend history" not in lowered and "ex-dividend" not in lowered:
        raise RuntimeError("stockanalysis dividend page missing history")
    return actions


def _nasdaq_actions(symbol: str, ticker: str) -> list[CorporateAction]:
    import requests

    rows: list[dict] = []
    last_error: Exception | None = None
    for asset in ("stocks", "etf"):
        try:
            response = requests.get(
                f"https://api.nasdaq.com/api/quote/{ticker}/dividends",
                params={"assetclass": asset},
                headers={"User-Agent": _USER_AGENT, "Accept": "application/json"},
                timeout=8,
            )
            response.raise_for_status()
            payload = response.json()
            found = (((payload.get("data") or {}).get("dividends") or {}).get("rows")) or []
            if found:
                rows = found
                break
        except Exception as exc:
            last_error = exc
    if not rows:
        if last_error:
            raise last_error
        return []
    actions: list[CorporateAction] = []
    for row in rows:
        kind_text = str(row.get("type") or "Cash")
        ex_date = _parse_date(row.get("exOrEffDate"))
        pay_date = _parse_date(row.get("paymentDate"))
        amount = _parse_us_amount(str(row.get("amount") or ""))
        if ex_date is None:
            continue
        entitlement = previous_session("us", ex_date)
        stock_like = "stock" in kind_text.lower() or "split" in kind_text.lower()
        if stock_like:
            actions.append(
                CorporateAction(
                    symbol=symbol,
                    kind="bonus",
                    ex_date=ex_date,
                    entitlement_date=entitlement,
                    pay_date=pay_date,
                    source="nasdaq",
                    unverified_reason="股票股息数量待核验",
                )
            )
            continue
        if amount is None or amount <= ZERO:
            continue
        actions.append(
            CorporateAction(
                symbol=symbol,
                kind="cash",
                ex_date=ex_date,
                entitlement_date=entitlement,
                pay_date=pay_date,
                per_share=amount.quantize(CASH_STEP),
                source="nasdaq",
                unverified_reason="" if pay_date else "缺少派息日",
            )
        )
    return actions


def fetch_us_actions(symbol: str) -> list[CorporateAction]:
    ticker = listed_ticker(symbol)
    if not ticker:
        raise RuntimeError("missing US ticker")
    try:
        return _stockanalysis_actions(symbol, ticker)
    except Exception as exc:
        status = getattr(getattr(exc, "response", None), "status_code", None)
        logger.warning("stockanalysis dividend lookup failed for %s: %s", symbol, exc)
        if status == 404:
            raise
        return _nasdaq_actions(symbol, ticker)


def fetch_actions(symbol: str) -> list[CorporateAction]:
    market = market_of(symbol)
    if market == "cn":
        return fetch_cn_actions(symbol)
    if market == "us":
        return fetch_us_actions(symbol)
    return []


def _cached_feed(symbol: str, loader: Callable[[str], list[CorporateAction]]) -> FeedResult:
    now = time.time()
    with _feed_lock:
        cached = _feed_cache.get(symbol)
        if cached and now - cached[0] < _CACHE_TTL:
            payload = cached[1]
            if isinstance(payload, Exception):
                return FeedResult(symbol=symbol, error=str(payload) or "数据源失败")
            return FeedResult(symbol=symbol, actions=payload)
    try:
        actions = loader(symbol)
        stored: list[CorporateAction] | Exception = actions
        result = FeedResult(symbol=symbol, actions=actions)
    except Exception as exc:
        logger.warning("dividend feed failed for %s: %s", symbol, exc)
        stored = exc
        result = FeedResult(symbol=symbol, error="数据源失败")
    with _feed_lock:
        _feed_cache[symbol] = (now, stored)
    return result


def clear_feed_cache() -> None:
    with _feed_lock:
        _feed_cache.clear()


def _marker(kind: str, ex_date: date | None) -> str:
    label = "送转" if kind == "bonus" else "除息"
    return f"{label} {ex_date.isoformat()}" if ex_date else label


def _booked_match(trades: list[Trade], item_symbol: str, kind: str, ex_date: date | None, pay_date: date | None, amount: Decimal | None, qty: Decimal | None) -> bool:
    marker = _marker(kind, ex_date)
    wanted = item_symbol.strip().upper()
    for trade in trades:
        if (trade.symbol or "").strip().upper() != wanted:
            continue
        notes = trade.notes or ""
        if marker and marker in notes:
            if kind == "cash" and trade.side == "Dividend":
                return True
            if kind == "bonus" and trade.side == "Bonus":
                return True
        trade_day = trade_session_date(wanted, trade.closing_time)
        if kind == "cash" and trade.side == "Dividend" and pay_date and trade_day == pay_date and amount is not None:
            booked = Decimal(trade.fill_price or 0)
            if Decimal(trade.qty or 0) != ZERO:
                booked = Decimal(trade.qty or 0) * Decimal(trade.fill_price or 0)
            if abs(booked - amount) <= AMOUNT_MATCH:
                return True
        if kind == "bonus" and trade.side == "Bonus" and pay_date and trade_day == pay_date and qty is not None:
            if abs(Decimal(trade.qty or 0) - qty) <= QTY_STEP:
                return True
    return False


def _held_symbols(trades: list[Trade], market: str) -> list[str]:
    symbols: list[str] = []
    seen: set[str] = set()
    for trade in trades:
        symbol = (trade.symbol or "").strip().upper()
        if not symbol or symbol in seen:
            continue
        if market_of(symbol) != market:
            continue
        if trade.side not in {"Buy", "Sell", "Bonus"}:
            continue
        seen.add(symbol)
        symbols.append(symbol)
    return symbols


def _first_trade_date(trades: list[Trade], symbol: str) -> date | None:
    days = [
        trade_session_date(symbol, trade.closing_time)
        for trade in trades
        if (trade.symbol or "").strip().upper() == symbol and trade.side in {"Buy", "Sell", "Bonus"}
    ]
    return min(days) if days else None


def _names(db: Session, symbols: list[str]) -> dict[str, str]:
    if not symbols:
        return {}
    rows = db.query(SymbolMeta).filter(SymbolMeta.symbol.in_(symbols)).all()
    return {row.symbol: row.name or "" for row in rows}


def pending_dividends(
    db: Session,
    *,
    market: str | None = None,
    today: date | None = None,
    loader: Callable[[str], list[CorporateAction]] | None = None,
) -> list[dict[str, Any]]:
    chosen = market or current_market()
    if chosen == "hk":
        return []
    as_of = today or date.today()
    trades = load_trades(db, settings.default_portfolio_id)
    symbols = _held_symbols(trades, chosen)
    names = _names(db, symbols)
    fetch = loader or fetch_actions
    items: list[dict[str, Any]] = []
    for symbol in symbols:
        feed = _cached_feed(symbol, fetch) if loader is None else FeedResult(symbol=symbol, actions=[])
        if loader is not None:
            try:
                feed = FeedResult(symbol=symbol, actions=loader(symbol))
            except Exception:
                feed = FeedResult(symbol=symbol, error="数据源失败")
        if feed.error:
            items.append(
                {
                    "key": f"{symbol}|unverified",
                    "symbol": symbol,
                    "name": names.get(symbol) or "",
                    "kind": "cash",
                    "entitlement_date": None,
                    "ex_date": None,
                    "pay_date": None,
                    "eligible_qty": None,
                    "per_share": None,
                    "cash_amount": None,
                    "bonus_qty": None,
                    "status": "unverified",
                    "bookable": False,
                    "message": "待核验",
                }
            )
            continue
        first_day = _first_trade_date(trades, symbol)
        for action in feed.actions:
            entitlement = action.entitlement_date
            if entitlement is None or (first_day and entitlement < first_day):
                continue
            qty = eligible_quantity(trades, symbol, entitlement) if entitlement <= as_of else eligible_quantity(trades, symbol, as_of)
            if qty <= ZERO:
                continue
            cash_amount = None
            bonus_qty = None
            if action.kind == "cash" and action.per_share is not None:
                cash_amount = (qty * action.per_share).quantize(CASH_STEP)
            if action.kind == "bonus" and action.bonus_ratio is not None:
                bonus_qty = (qty * action.bonus_ratio).quantize(QTY_STEP)
            status = "ready"
            message = ""
            bookable = True
            if action.unverified_reason or (action.kind == "cash" and cash_amount is None) or (action.kind == "bonus" and not bonus_qty):
                status = "unverified"
                message = action.unverified_reason or "待核验"
                bookable = False
            elif entitlement > as_of:
                status = "waiting"
                message = "资格日未到"
                bookable = False
            elif action.pay_date is None:
                status = "unverified"
                message = "缺少派息日"
                bookable = False
            elif action.pay_date > as_of:
                status = "waiting"
                message = "派息日未到"
                bookable = False
            booked = _booked_match(
                trades,
                symbol,
                action.kind,
                action.ex_date,
                action.pay_date,
                cash_amount,
                bonus_qty,
            )
            if booked:
                status = "booked"
                message = "已入账"
                bookable = False
            key_date = (action.ex_date or entitlement).isoformat()
            items.append(
                {
                    "key": f"{symbol}|{key_date}|{action.kind}",
                    "symbol": symbol,
                    "name": names.get(symbol) or "",
                    "kind": action.kind,
                    "entitlement_date": entitlement.isoformat(),
                    "ex_date": action.ex_date.isoformat() if action.ex_date else None,
                    "pay_date": action.pay_date.isoformat() if action.pay_date else None,
                    "eligible_qty": float(qty),
                    "per_share": float(action.per_share) if action.per_share is not None else None,
                    "cash_amount": float(cash_amount) if cash_amount is not None else None,
                    "bonus_qty": float(bonus_qty) if bonus_qty is not None else None,
                    "status": status,
                    "bookable": bookable,
                    "message": message,
                }
            )
    items.sort(key=lambda row: (row["pay_date"] or "", row["symbol"], row["kind"]), reverse=True)
    return items


def _closing_time(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, 23, 0, 0)


def book_dividends(
    db: Session,
    selections: list[dict[str, Any]],
    *,
    market: str | None = None,
    today: date | None = None,
    loader: Callable[[str], list[CorporateAction]] | None = None,
) -> dict[str, Any]:
    pending = {item["key"]: item for item in pending_dividends(db, market=market, today=today, loader=loader)}
    booked = []
    skipped = []
    for selection in selections:
        key = str(selection.get("key") or "")
        item = pending.get(key)
        if not item or not item["bookable"]:
            skipped.append({"key": key, "reason": (item or {}).get("message") or "不可入账"})
            continue
        pay_date = date.fromisoformat(item["pay_date"])
        if item["kind"] == "cash":
            amount = selection.get("cash_amount")
            cash = Decimal(str(amount)) if amount is not None else Decimal(str(item["cash_amount"]))
            if cash < ZERO:
                skipped.append({"key": key, "reason": "金额无效"})
                continue
            trade = Trade(
                portfolio_id=settings.default_portfolio_id,
                symbol=item["symbol"],
                side="Dividend",
                qty=ZERO,
                fill_price=cash.quantize(CASH_STEP),
                commission=ZERO,
                closing_time=_closing_time(pay_date),
                notes=_marker("cash", date.fromisoformat(item["ex_date"]) if item["ex_date"] else pay_date),
            )
        else:
            qty = Decimal(str(item["bonus_qty"]))
            trade = Trade(
                portfolio_id=settings.default_portfolio_id,
                symbol=item["symbol"],
                side="Bonus",
                qty=qty,
                fill_price=ZERO,
                commission=ZERO,
                closing_time=_closing_time(pay_date),
                notes=_marker("bonus", date.fromisoformat(item["ex_date"]) if item["ex_date"] else pay_date),
            )
        db.add(trade)
        booked.append(key)
    if booked:
        db.query(DailyNav).filter(DailyNav.portfolio_id == settings.default_portfolio_id).delete()
        db.commit()
    return {"booked": booked, "skipped": skipped}
