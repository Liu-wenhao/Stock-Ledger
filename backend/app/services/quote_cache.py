from __future__ import annotations

from concurrent.futures import Future
from copy import deepcopy
from datetime import datetime
import logging
import threading
import time
from typing import Callable
from zoneinfo import ZoneInfo

from app.core.config import get_settings
from app.services.market_scope import market_of
from app.services.symbols import to_market_symbol

logger = logging.getLogger(__name__)
_cache: dict[tuple[str, str, str], tuple[float, dict]] = {}
_inflight: dict[tuple[str, str, str], Future] = {}
_lock = threading.Lock()


def _key(symbol: str) -> tuple[str, str, str]:
    market = market_of(symbol)
    zone = {"cn": "Asia/Shanghai", "hk": "Asia/Hong_Kong"}.get(market, "America/New_York")
    day = datetime.now(ZoneInfo(zone)).date().isoformat()
    return market, (to_market_symbol(symbol) or symbol).upper(), day


def cached_quotes(
    symbols: list[str], fetcher: Callable[[list[str]], dict], *, force: bool = False,
) -> dict[str, dict]:
    mapping = {symbol: _key(symbol) for symbol in dict.fromkeys(symbols) if symbol}
    if not mapping:
        return {}
    owned: dict[tuple[str, str, str], str] = {}
    pending: dict[tuple[str, str, str], Future] = {}
    resolved: dict[tuple[str, str, str], dict] = {}
    now = time.monotonic()
    with _lock:
        for symbol, key in mapping.items():
            cached = _cache.get(key)
            if cached and cached[0] > now and not force:
                resolved[key] = cached[1]
                continue
            future = _inflight.get(key)
            if future is not None:
                pending[key] = future
                continue
            future = Future()
            _inflight[key] = future
            pending[key] = future
            owned[key] = symbol
    if owned:
        fetched: dict[str, dict] = {}
        try:
            response = fetcher(list(owned.values()))
            fetched = response if isinstance(response, dict) else {}
        except Exception:
            logger.exception("shared quote refresh failed")
        finally:
            ttl = max(1, int(get_settings().quote_cache_seconds or 60))
            completed = time.monotonic()
            with _lock:
                for key, symbol in owned.items():
                    quote = fetched.get(symbol) or {}
                    lifetime = ttl if quote.get("price") is not None else min(ttl, 10)
                    _cache[key] = completed + lifetime, deepcopy(quote)
                    _inflight.pop(key).set_result(quote)
                while len(_cache) > 512:
                    _cache.pop(next(iter(_cache)))
    for key, future in pending.items():
        try:
            resolved[key] = future.result(timeout=15)
        except TimeoutError:
            resolved[key] = {}
    return {symbol: deepcopy(resolved.get(key, {})) for symbol, key in mapping.items()}
