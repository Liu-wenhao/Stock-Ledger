"""Symbol helpers: normalize EXCHANGE:TICKER values for market providers."""

from __future__ import annotations

EXCHANGE_SUFFIX = {
    "HKEX": ".HK",
    "SSE": ".SS",
    "SZSE": ".SZ",
    "LSE": ".L",
    "TSE": ".T",
}

# Ledger names that are not listed tickers. Quotes and daily bars use the listed symbol.
TICKER_ALIASES = {
    "GOOGLE": "GOOGL",
}


def split_symbol(symbol: str | None) -> tuple[str | None, str | None]:
    if not symbol:
        return None, None
    s = symbol.strip().upper()
    if s in {"CASH", "USD"}:
        return None, s
    if ":" in s:
        exchange, ticker = s.split(":", 1)
        return exchange, ticker
    return None, s


def listed_ticker(symbol: str | None) -> str | None:
    """Ticker used by quote and bar providers. Blank cash symbols stay empty."""
    _, ticker = split_symbol(symbol)
    if not ticker or ticker in {"CASH", "USD"}:
        return None
    return TICKER_ALIASES.get(ticker, ticker)


def to_market_symbol(symbol: str | None) -> str | None:
    exchange, ticker = split_symbol(symbol)
    ticker = listed_ticker(symbol)
    if not ticker:
        return None
    if exchange and exchange in EXCHANGE_SUFFIX:
        # HK tickers often need numeric padding; leave as-is for now
        return f"{ticker}{EXCHANGE_SUFFIX[exchange]}"
    return ticker


def exchange_of(symbol: str | None) -> str | None:
    exchange, _ = split_symbol(symbol)
    return exchange


def quote_code(symbol: str | None) -> str | None:
    """Tencent quote prefix. US symbols stay on the existing us/gb path."""
    exchange, ticker = split_symbol(symbol)
    if not ticker:
        return None
    if exchange == "SSE":
        return f"sh{ticker.lower()}"
    if exchange == "SZSE":
        return f"sz{ticker.lower()}"
    if exchange == "HKEX":
        return f"hk{ticker.lower()}"
    return None
