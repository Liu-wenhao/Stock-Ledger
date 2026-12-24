from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from datetime import date

from app.services.trading_sessions import _calendar

WARMUP_BARS = 120
HISTORY_DEPTH = 140
MARKET_CURRENCIES = {"us": "USD", "cn": "CNY", "hk": "HKD"}
MARKET_TIMEZONES = {"us": "America/New_York", "cn": "Asia/Shanghai", "hk": "Asia/Hong_Kong"}


@dataclass(frozen=True)
class BacktestOptions:
    execution: str = "current_close"
    risk_free_rate_pct: float = 0.0
    slippage_multiplier: float = 1.0

    def __post_init__(self):
        if self.execution not in {"next_open", "current_close"}:
            raise ValueError("成交口径必须为 next_open 或 current_close")
        if not math.isfinite(self.risk_free_rate_pct) or not -5 <= self.risk_free_rate_pct <= 30:
            raise ValueError("无风险年化参考必须在 -5% 至 30% 之间")
        if not math.isfinite(self.slippage_multiplier) or not 1 <= self.slippage_multiplier <= 5:
            raise ValueError("滑点倍数必须在 1 至 5 之间")


@dataclass(frozen=True)
class BacktestSnapshot:
    market: str
    symbols: tuple[str, ...]
    names: dict[str, str | None]
    histories: dict[str, list[dict]]
    errors: dict[str, str]
    invalid_counts: dict[str, int]
    source_warnings: dict[str, list[str]]
    sleeves: tuple[str, ...]
    stakes: tuple[float, ...]
    total: float
    idle: float
    start: date | None
    end: date
    requested_start: date | None
    requested_end: date | None
    data_version: str
    index_bars: list[dict]


def normalize_bars(bars: list[dict], *, end: date | None = None) -> tuple[list[dict], int, list[str]]:
    records: dict[str, dict] = {}
    invalid = 0
    duplicates = 0
    ignored = 0
    for bar in bars:
        try:
            day = date.fromisoformat(str(bar["d"])[:10])
            if end is not None and day > end:
                ignored += 1
                continue
            prices = {field: float(bar[field]) for field in ("o", "h", "l", "c")}
            volume = float(bar["v"])
            if not all(math.isfinite(value) and value > 0 for value in prices.values()):
                raise ValueError("invalid price")
            if not math.isfinite(volume) or volume < 0:
                raise ValueError("invalid volume")
            if prices["h"] < max(prices.values()) or prices["l"] > min(prices.values()):
                raise ValueError("invalid OHLC range")
            key = day.isoformat()
            if key in records:
                duplicates += 1
                continue
            records[key] = {"d": key, **prices, "v": volume}
        except (TypeError, ValueError, KeyError, OverflowError):
            invalid += 1
    warnings = []
    if invalid:
        warnings.append(f"{invalid} 根日线缺少真实 OHLC/成交量或数值不合法，未使用收盘价补造")
    if duplicates:
        invalid += duplicates
        warnings.append(f"{duplicates} 根重复日期日线，不能据此确认唯一历史价格")
    if ignored:
        warnings.append(f"已排除截止日之后的 {ignored} 根日线")
    return [records[key] for key in sorted(records)], invalid, warnings


def session_days(market: str, start: date, end: date) -> list[str]:
    if start > end:
        return []
    if market not in MARKET_TIMEZONES:
        raise ValueError("回测仅支持美股、A股和港股")
    try:
        return [stamp.date().isoformat() for stamp in _calendar(market).sessions_in_range(start.isoformat(), end.isoformat())]
    except Exception as exception:
        raise ValueError("无法取得交易日历，未用自然日或工作日假造交易日") from exception


def data_fingerprint(payload: dict) -> str:
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:24]


def coverage_row(snapshot: BacktestSnapshot, symbol: str, start: date | None, end: date) -> dict:
    from app.services.price_history import uses_market_store

    bars = snapshot.histories.get(symbol, [])
    dates = [bar["d"] for bar in bars if bar["d"] <= end.isoformat()]
    first = start.isoformat() if start else (dates[0] if dates else "")
    window = [day for day in dates if first <= day <= end.isoformat()]
    warmup = sum(day < first for day in dates)
    invalid = snapshot.invalid_counts.get(symbol, 0)
    error = snapshot.errors.get(symbol, "")
    warnings = list(snapshot.source_warnings.get(symbol, []))
    missing = 0
    try:
        expected = session_days(snapshot.market, date.fromisoformat(first), end) if first else []
        available = set(window)
        missing = len(set(expected) - available)
        historical_sessions = session_days(snapshot.market, date.fromisoformat(dates[0]), end) if dates else []
        unexpected = len(set(dates) - set(historical_sessions))
        if unexpected:
            warnings.append(f"历史中有 {unexpected} 根非交易日日线，不能用于指标预热或收益评价")
            invalid += unexpected
    except ValueError as exception:
        error = error or str(exception)
    if not window:
        warnings.append("评价区间没有有效日线")
    if warmup < WARMUP_BARS:
        warnings.append(f"评价起点之前仅有 {warmup} 根日线，少于 {WARMUP_BARS} 根预热要求")
    if missing:
        warnings.append(f"评价区间缺少 {missing} 个交易日，可能停牌或缺数据；未补造价格")
    return {
        "symbol": symbol,
        "name": snapshot.names.get(symbol),
        "source": "market_bar" if uses_market_store(symbol) else "daily_bar",
        "available_start": dates[0] if dates else None,
        "available_end": dates[-1] if dates else None,
        "bars": len(dates),
        "window_bars": len(window),
        "warmup_bars": warmup,
        "missing_sessions": missing,
        "invalid_bars": invalid,
        "complete": bool(window) and not error and not invalid and not missing and warmup >= WARMUP_BARS,
        "error": error,
        "warnings": warnings,
    }
