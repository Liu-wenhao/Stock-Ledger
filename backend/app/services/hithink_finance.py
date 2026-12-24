"""Optional Tonghuashun Financial-API client for A-share enhancement.

Does not replace Eastmoney / AkShare / Baostock. When HITHINK_FINANCE_API_KEY is
set, it can fill CN quote and daily-bar gaps, and expose structured financials.
US and HK are out of scope for the public API.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import logging
import time
from typing import Any

import requests

from app.core.config import get_settings
from app.services.market_scope import market_of
from app.services.symbols import split_symbol

logger = logging.getLogger(__name__)

_down_until = 0.0
_BATCH = 10


def configured() -> bool:
    return bool((get_settings().hithink_finance_api_key.get_secret_value() or "").strip())


def status() -> dict[str, Any]:
    settings = get_settings()
    return {
        "provider": "hithink_finance",
        "label": "同花顺金融数据",
        "configured": configured(),
        "base_url": (settings.hithink_finance_base_url or "https://fuyao.aicubes.cn").rstrip("/"),
        "scope": "cn",
        "note": "A 股增强候选：行情快照、前复权日线、财务报表；不覆盖美股/港股完整行情。",
    }


def thscode(symbol: str) -> str | None:
    if market_of(symbol) != "cn":
        return None
    exchange, ticker = split_symbol(symbol)
    if not ticker:
        return None
    if exchange == "SSE":
        return f"{ticker}.SH"
    if exchange == "SZSE":
        return f"{ticker}.SZ"
    return None


def _api_key() -> str:
    return (get_settings().hithink_finance_api_key.get_secret_value() or "").strip()


def _base() -> str:
    return (get_settings().hithink_finance_base_url or "https://fuyao.aicubes.cn").rstrip("/")


def _cooldown() -> int:
    return max(1, int(get_settings().hithink_finance_cooldown_seconds or 15))


def _number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number


def _get(path: str, params: dict[str, Any]) -> dict[str, Any]:
    global _down_until
    if not configured():
        return {}
    if time.time() < _down_until:
        return {}
    key = _api_key()
    try:
        response = requests.get(
            f"{_base()}{path}",
            params=params,
            headers={"X-api-key": key, "Accept": "application/json"},
            timeout=(4, 20),
        )
        if response.status_code == 429:
            _down_until = time.time() + _cooldown()
            logger.warning("同花顺金融数据限流，冷却 %s 秒。", _cooldown())
            return {}
        response.raise_for_status()
        payload = response.json()
    except Exception as exc:
        _down_until = time.time() + _cooldown()
        logger.warning("同花顺金融数据请求失败 %s: %s", path, exc)
        return {}
    if not isinstance(payload, dict):
        return {}
    code = payload.get("code")
    if code == 4001:
        _down_until = time.time() + _cooldown()
        logger.warning("同花顺金融数据频率超限，冷却 %s 秒。", _cooldown())
        return {}
    if code != 0:
        logger.warning("同花顺金融数据业务失败 %s code=%s message=%s", path, code, payload.get("message"))
        return {}
    data = payload.get("data")
    return data if isinstance(data, dict) else {}


def fetch_quotes(symbols: list[str]) -> dict[str, dict[str, Any]]:
    """CN quote snapshots keyed by ledger symbols."""
    from app.services.data_sources import _quote_from_ohlc

    out: dict[str, dict[str, Any]] = {}
    mapping = {symbol: thscode(symbol) for symbol in symbols}
    mapping = {symbol: code for symbol, code in mapping.items() if code}
    codes = list(dict.fromkeys(mapping.values()))
    if not codes:
        return out
    by_code: dict[str, dict] = {}
    for offset in range(0, len(codes), _BATCH):
        chunk = codes[offset : offset + _BATCH]
        data = _get("/api/a-share/prices/snapshot", {"thscodes": ",".join(chunk)})
        for item in data.get("item") or []:
            if not isinstance(item, dict):
                continue
            code = str(item.get("thscode") or "").upper()
            if code:
                by_code[code] = item
    for symbol, code in mapping.items():
        item = by_code.get(code.upper())
        if not item:
            continue
        close = _number(item.get("last_price"))
        if close is None:
            continue
        out[symbol] = _quote_from_ohlc(
            close=close,
            prev=_number(item.get("prev_price")),
            opened=_number(item.get("open_price")),
            high=_number(item.get("high_price")),
            low=_number(item.get("low_price")),
            volume=_number(item.get("volume")),
        )
    return out


def fetch_daily_bars(symbol: str, *, start: date | None = None, end: date | None = None) -> list[dict]:
    """Forward-adjusted daily bars for one CN symbol."""
    code = thscode(symbol)
    if not code:
        return []
    through = end or date.today()
    first = start or (through - timedelta(days=800))
    if first > through:
        return []
    start_ms = int(datetime.combine(first, datetime.min.time(), timezone.utc).timestamp() * 1000)
    end_ms = int(datetime.combine(through, datetime.max.time(), timezone.utc).timestamp() * 1000)
    data = _get(
        "/api/a-share/prices/historical",
        {
            "thscode": code,
            "interval": "1d",
            "start": start_ms,
            "end": end_ms,
            "adjust": "forward",
        },
    )
    bars = []
    for item in data.get("item") or []:
        if not isinstance(item, dict):
            continue
        stamp = item.get("date_ms")
        close = _number(item.get("close_price"))
        if stamp is None or close is None:
            continue
        try:
            day = datetime.fromtimestamp(int(stamp) / 1000, timezone.utc).date().isoformat()
        except (TypeError, ValueError, OSError, OverflowError):
            continue
        volume = _number(item.get("volume")) or 0.0
        turnover = _number(item.get("turnover")) or (close * volume)
        bars.append(
            {
                "d": day,
                "o": _number(item.get("open_price")) or close,
                "h": _number(item.get("high_price")) or close,
                "l": _number(item.get("low_price")) or close,
                "c": close,
                "v": volume,
                "dol": turnover,
            }
        )
    bars.sort(key=lambda bar: bar["d"])
    return bars


_STATEMENT_KEYS = (
    "fiscal_year",
    "fiscal_period",
    "operating_income",
    "operating_profit",
    "net_profit",
    "parent_holder_net_profit",
    "basic_eps",
    "assets_total",
    "total_current_assets",
    "total_debt",
    "holder_equity_total",
    "cash",
    "act_cash_flow_net",
    "invest_cash_flow_net",
    "financing_cash_flow_net",
)


def _period_label(row: dict[str, Any]) -> str:
    year = row.get("fiscal_year")
    fiscal = row.get("fiscal_period")
    if year and fiscal:
        return f"{year}{fiscal}"
    stamp = row.get("period_end_ms") or row.get("report_date_ms")
    if isinstance(stamp, (int, float)):
        try:
            return datetime.fromtimestamp(int(stamp) / 1000, timezone.utc).date().isoformat()
        except (OSError, OverflowError, ValueError):
            pass
    return str(stamp or "")


def _report_code(row: dict[str, Any]) -> str | None:
    year = row.get("fiscal_year")
    fiscal = str(row.get("fiscal_period") or "").upper()
    if not year:
        return None
    quarter = {"FY": "4", "Q1": "1", "Q2": "2", "Q3": "3", "Q4": "4"}.get(fiscal)
    if not quarter:
        return None
    return f"{int(year)}-{quarter}"


def fetch_financial_fields(symbol: str, *, limit: int = 4) -> list[dict[str, str]]:
    """Flatten recent CN financial statements into research-style label/value fields."""
    code = thscode(symbol)
    if not code:
        return []
    fields: list[dict[str, str]] = []
    take = max(1, min(int(limit), 20))
    latest_report: str | None = None

    valuation = _get("/api/a-share/valuations/snapshot", {"thscodes": code})
    for row in valuation.get("item") or []:
        if not isinstance(row, dict):
            continue
        summary = []
        for key in ("pe_ttm", "pe_mrq", "pb_mrq", "ps_ttm", "pcf_ttm", "name"):
            value = row.get(key)
            if value not in (None, "", [], {}):
                summary.append(f"{key}={value}")
        if summary:
            fields.append({"label": "同花顺 · 估值快照", "value": " | ".join(summary)[:1200]})

    for path, label in (
        ("/api/a-share/financials/income-statements", "利润表"),
        ("/api/a-share/financials/balance-sheets", "资产负债表"),
        ("/api/a-share/financials/cash-flow-statements", "现金流量表"),
    ):
        data = _get(path, {"thscode": code, "period": "annual", "limit": take})
        items = [row for row in (data.get("item") or []) if isinstance(row, dict)]
        if not items:
            continue
        if latest_report is None:
            latest_report = _report_code(items[0])
        fields.append({"label": f"同花顺 · {label}", "value": f"最近 {len(items)} 个年报"})
        for row in items[:3]:
            summary = []
            for key in _STATEMENT_KEYS:
                value = row.get(key)
                if value in (None, "", [], {}):
                    continue
                summary.append(f"{key}={value}")
            if summary:
                fields.append({"label": f"{label} {_period_label(row)}", "value": " | ".join(summary)[:1200]})

    report = latest_report or f"{date.today().year}-1"
    indicators = _get("/api/a-share/financials/indicators", {"thscode": code, "report": report})
    abilities = indicators.get("abilities") if isinstance(indicators, dict) else None
    if isinstance(abilities, list) and abilities:
        fields.append({"label": "同花顺 · 财务指标", "value": f"报告期 {report}"})
        for ability in abilities[:5]:
            if not isinstance(ability, dict):
                continue
            name = ability.get("ability") or "指标"
            parts = []
            for item in ability.get("indicators") or []:
                if not isinstance(item, dict):
                    continue
                index_id = item.get("index_id")
                value = item.get("value")
                if index_id and value not in (None, "", [], {}):
                    parts.append(f"{index_id}={value}")
            if parts:
                fields.append({"label": f"指标 {name}", "value": " | ".join(parts[:12])[:1200]})
    return fields[:30]
