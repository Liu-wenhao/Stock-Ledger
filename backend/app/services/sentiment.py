"""Market-wide sentiment from public daily series.

Breadth is the advance/decline count of the largest 500 US names on the
Sina US list (a large-cap tape, not the full NYSE). VIX is the Cboe daily
history file. Index paths are the Sina daily bars for the S&P 500 and Nasdaq.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from statistics import median, mean

from app.services.bars import chart_since
from app.services.market import _request_text
from app.services.market_bars import _price

logger = logging.getLogger(__name__)

_CACHE_SECONDS = 600
_LIVE_BREADTH_SECONDS = 180
_lock = threading.Lock()
_caches: dict[str, dict] = {}

_VIX_URL = "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv"
_INDEXES = (("标普 500", ".inx"), ("道琼斯", ".dji"), ("纳斯达克 100", ".ndx"))
_ARMS_INDEX = {
    "us": ("纳斯达克 100", ".ndx"),
    "cn": ("中证全指", "SSE:000985"),
    "hk": ("恒生指数", "HKEX:HSI"),
}


def build_market_sentiment(db=None, market: str = "us") -> dict:
    market = market if market in {"us", "cn", "hk"} else "us"
    now = time.time()
    owner = False
    cached_hit = None
    event = None
    with _lock:
        slot = _caches.setdefault(market, {"at": 0.0, "payload": None, "event": None})
        # Drop a cache built before CSI 300 / STAR / ChiNext books shipped.
        cached = slot["payload"]
        if (
            market == "cn"
            and cached
            and not any(item.get("key") == "cn_star" for item in (cached.get("books") or []))
        ):
            slot["payload"] = None
            cached = None
        if (
            market == "cn"
            and cached
            and any(
                item.get("key") == "cn_all" and not item.get("narrow")
                for item in (cached.get("books") or [])
            )
        ):
            slot["payload"] = None
            cached = None
        # Drop caches still titled 沪深全A after the rename to 全市场.
        if (
            market == "cn"
            and cached
            and any(
                item.get("key") == "cn_all"
                and str(item.get("universe") or "").startswith("沪深全A")
                for item in (cached.get("books") or [])
            )
        ):
            slot["payload"] = None
            cached = None
        # Drop US caches still using 纳斯达克综合指数 (.ixic) instead of 纳指100.
        if (
            market == "us"
            and cached
            and any(item.get("name") == "纳斯达克" for item in (cached.get("indexes") or []))
        ):
            slot["payload"] = None
            cached = None
        if cached is not None and now - slot["at"] < _CACHE_SECONDS:
            cached_hit = cached
        else:
            event = slot["event"]
            if event is None:
                event = threading.Event()
                slot["event"] = event
                owner = True
    if cached_hit is not None:
        return _finish(cached_hit, market)
    if not owner:
        event.wait(timeout=90)
        with _lock:
            payload = _caches[market]["payload"]
        return _finish(payload or _build(db, market), market)
    try:
        payload = _build(db, market)
        with _lock:
            _caches[market]["at"] = time.time()
            _caches[market]["payload"] = payload
        return _finish(payload, market)
    finally:
        event.set()
        with _lock:
            slot = _caches[market]
            if slot["event"] is event:
                slot["event"] = None


def _finish(payload: dict | None, market: str) -> dict | None:
    if not payload:
        return payload
    if market == "us":
        payload = _overlay_open_session(payload)
    elif market in {"cn", "hk"}:
        payload = _overlay_listed_session(payload, market)
    if market != "hk":
        _attach_arms_reading(payload, market)
    return payload


def _build(db=None, market: str = "us") -> dict:
    if market == "cn":
        return _build_listed(db, market)
    if market == "hk":
        return _build_listed(db, market)
    from app.core.database import SessionLocal

    own_db = db is None
    if own_db:
        db = SessionLocal()
    try:
        vix = _vix(db)
        indexes = [_index(db, name, symbol) for name, symbol in _INDEXES]
        arms_index = _arms_index_series(db, "us", indexes)
    finally:
        if own_db:
            db.close()
    as_of = None
    for item in indexes:
        if item["history"]:
            as_of = item["history"][-1]["date"]
    if as_of is None and vix["history"]:
        as_of = vix["history"][-1]["date"]
    label, tone, note = _read(None, vix)
    return {
        "as_of": as_of,
        "label": label,
        "tone": tone,
        "note": note,
        "breadth": None,
        "vix": vix,
        "indexes": indexes,
        "arms_index": arms_index,
    }


def _read(breadth: dict | None, vix: dict) -> tuple[str, str, str]:
    ratio = None if not breadth else breadth.get("up_ratio")
    vs = vix.get("vs_ma20")
    if ratio is None:
        return "中性", "info", "涨跌家数这次没有取到，只看波动和指数。"
    if vs is not None and vs > 15 and ratio < 40:
        return "偏恐慌", "danger", "VIX 高于自己的 20 日均线，同时市值前 500 里下跌的更多。"
    if vs is not None and vs < -10 and ratio > 65:
        return "偏亢奋", "warning", "VIX 低于自己的 20 日均线，同时上涨家数明显占优。"
    if ratio < 40:
        return "偏弱", "warning", "市值前 500 里下跌家数更多。"
    if ratio > 60:
        return "偏强", "success", "市值前 500 里上涨家数更多。"
    return "中性", "info", "涨跌家数接近对半，没有单边情绪。"


def _arms_value(up: int, down: int, up_size: float, down_size: float) -> float | None:
    """TRIN = (advancers / decliners) / (advancing size / declining size)."""
    if up < 1 or down < 1 or up_size <= 0 or down_size <= 0:
        return None
    return round((up / down) / (up_size / down_size), 2)


def _breadth_payload(
    universe: str,
    up: int,
    down: int,
    flat: int,
    arms: float | None,
    *,
    changes: list[float] | None = None,
    minimum: int = 100,
) -> dict | None:
    count = up + down + flat
    if count < minimum:
        return None
    payload = {
        "universe": universe,
        "count": count,
        "advancers": up,
        "decliners": down,
        "unchanged": flat,
        "up_ratio": round(up / count * 100, 1),
        "arms": arms,
        "median_change": None,
        "strong_up": None,
        "strong_down": None,
    }
    if changes:
        payload["median_change"] = round(median(changes), 2)
        payload["strong_up"] = sum(1 for value in changes if value >= 2)
        payload["strong_down"] = sum(1 for value in changes if value <= -2)
    return payload


def _fetch_vix_bars() -> list[dict]:
    request = urllib.request.Request(_VIX_URL, headers={"User-Agent": "stock-ledger"})
    with urllib.request.urlopen(request, timeout=12) as response:
        text = response.read().decode("utf-8", errors="replace")
    bars: list[dict] = []
    for line in text.splitlines()[1:]:
        cells = [cell.strip() for cell in line.split(",")]
        if len(cells) < 5 or not cells[4]:
            continue
        parts = cells[0].split("/")
        if len(parts) != 3:
            continue
        try:
            opened, high, low, close = (float(cells[i]) for i in range(1, 5))
        except ValueError:
            continue
        month, day, year = parts
        bars.append(
            {
                "d": f"{year}-{int(month):02d}-{int(day):02d}",
                "o": opened,
                "h": high,
                "l": low,
                "c": close,
                "v": 0,
                "dol": 0,
            }
        )
    return bars


def _vix(db) -> dict:
    from app.services.bars import load_bars

    empty = {"last": None, "day_change": None, "ma20": None, "vs_ma20": None, "history": []}
    try:
        bars = load_bars(db, "VIX", _fetch_vix_bars)
    except Exception:
        return empty
    closes = [(bar["d"], bar["c"]) for bar in bars]
    if len(closes) < 2:
        return empty
    floor = chart_since().isoformat()
    tail = [(day, price) for day, price in closes if day >= floor]
    if len(tail) < 2:
        return empty
    window = [price for _, price in closes[-20:]]
    last = tail[-1][1]
    prev = tail[-2][1]
    ma20 = mean(window) if len(window) >= 2 else None
    return {
        "last": round(last, 2),
        "day_change": round((last / prev - 1) * 100, 2) if prev else None,
        "ma20": None if ma20 is None else round(ma20, 2),
        "vs_ma20": None if not ma20 else round((last / ma20 - 1) * 100, 1),
        "history": [{"date": day, "close": round(price, 2)} for day, price in tail],
    }


def _ma20_fields(closes: list[float], last: float) -> dict:
    window = closes[-20:]
    ma20 = round(mean(window), 2) if len(window) >= 20 else None
    return {
        "ma20": ma20,
        "vs_ma20": None if not ma20 else round((last / ma20 - 1) * 100, 2),
    }


def _index(db, name: str, symbol: str) -> dict:
    from app.services.bars import load_sina_bars

    empty = {"name": name, "last": None, "day_change": None, "ret_5d": None, "ma20": None, "vs_ma20": None, "history": []}
    try:
        rows = load_sina_bars(db, symbol)
    except Exception:
        return empty
    bars = [(row["d"], row["c"]) for row in rows if row.get("c")]
    if len(bars) < 2:
        return empty
    floor = chart_since().isoformat()
    tail = [(day, price) for day, price in bars if day >= floor]
    if len(tail) < 2:
        return empty
    last = bars[-1][1]
    prev = bars[-2][1]
    base = bars[-6][1] if len(bars) >= 6 else None
    return {
        "name": name,
        "last": round(last, 2),
        "day_change": round((last / prev - 1) * 100, 2) if prev else None,
        "ret_5d": None if not base else round((last / base - 1) * 100, 2),
        **_ma20_fields([price for _, price in bars], last),
        "history": [{"date": day, "close": round(price, 2)} for day, price in tail],
    }


def _push_today(item: dict, close: float, day: str) -> None:
    history = item["history"]
    point = {"date": day, "close": round(close, 2)}
    if history and history[-1]["date"] == day:
        history[-1] = point
    else:
        history.append(point)
    floor = chart_since().isoformat()
    item["history"] = [point for point in history if point["date"] >= floor]
    last = history[-1]["close"]
    prev = history[-2]["close"] if len(history) >= 2 else None
    base = history[-6]["close"] if len(history) >= 6 else None
    item["last"] = last
    item["day_change"] = round((last / prev - 1) * 100, 2) if prev else None
    if "ret_5d" in item:
        item["ret_5d"] = None if not base else round((last / base - 1) * 100, 2)
    if "ma20" in item:
        window = [point["close"] for point in item["history"][-20:]]
        item["ma20"] = round(mean(window), 2) if len(window) >= 20 else None
        item["vs_ma20"] = None if not item["ma20"] else round((last / item["ma20"] - 1) * 100, 2)


def _overlay_open_session(payload: dict | None) -> dict | None:
    """Attach today's live print for the charts. The cached body stays on completed sessions."""
    if not payload:
        return payload
    from app.services.bars import bar_key, cash_session_closed, open_session_bars

    if cash_session_closed():
        return payload
    wanted = {name: symbol for name, symbol in _INDEXES}
    wanted[_ARMS_INDEX["us"][0]] = _ARMS_INDEX["us"][1]
    bars = open_session_bars([*wanted.values(), "VIX"])
    indexes = []
    for item in payload.get("indexes") or []:
        copy = {**item, "history": [dict(point) for point in item.get("history") or []]}
        bar = bars.get(bar_key(wanted.get(item.get("name"), "")))
        if bar:
            _push_today(copy, bar["c"], bar["d"])
        indexes.append(copy)
    vix = payload.get("vix") or {}
    vix = {**vix, "history": [dict(point) for point in vix.get("history") or []]}
    vix_bar = bars.get(bar_key("VIX"))
    if vix_bar:
        _push_today(vix, vix_bar["c"], vix_bar["d"])
    arms = payload.get("arms_index")
    if arms:
        arms = {**arms, "history": [dict(point) for point in arms.get("history") or []]}
        bar = bars.get(bar_key(_ARMS_INDEX["us"][1]))
        if bar:
            _push_today(arms, bar["c"], bar["d"])
    as_of = payload.get("as_of")
    for item in indexes:
        if item.get("history"):
            as_of = item["history"][-1]["date"]
    return {**payload, "indexes": indexes, "vix": vix, "arms_index": arms, "as_of": as_of}


def _overlay_listed_session(payload: dict | None, market: str) -> dict | None:
    """Today's index print stays off the daily bars until the cash close. Lunch keeps the morning print."""
    if not payload or market not in {"cn", "hk"}:
        return payload
    from app.services.bars import _local_now, _local_session, cn_frozen, hk_frozen
    from app.services.market import _fetch_cn_hk_quotes

    if market == "cn":
        local = _local_now("Asia/Shanghai", None)
        frozen = cn_frozen()
        pairs = _CN_INDEXES
    else:
        local = _local_now("Asia/Hong_Kong", None)
        frozen = hk_frozen()
        pairs = _HK_INDEXES
    session = _local_session(local, 9 * 60 + 30)
    if frozen >= session:
        return payload
    wanted = {name: symbol for name, symbol in pairs}
    arms_name, arms_symbol = _ARMS_INDEX[market]
    wanted[arms_name] = arms_symbol
    quotes = _fetch_cn_hk_quotes(list(dict.fromkeys(wanted.values())))
    prices: dict[str, float] = {}
    for symbol, quote in quotes.items():
        stamp = quote.get("price_as_of")
        price = quote.get("price")
        if price is None or stamp is None or stamp.date() != session:
            continue
        prices[symbol] = float(price)

    def paint(item: dict, symbol: str) -> dict:
        copy = {**item, "history": [dict(point) for point in item.get("history") or []]}
        close = prices.get(symbol)
        if close:
            _push_today(copy, close, session.isoformat())
        return copy

    indexes = [paint(item, wanted.get(item.get("name"), "")) for item in payload.get("indexes") or []]
    arms = payload.get("arms_index")
    if arms:
        arms = paint(arms, arms_symbol)
    as_of = payload.get("as_of")
    for item in indexes:
        if item.get("history"):
            as_of = item["history"][-1]["date"]
    return {**payload, "indexes": indexes, "arms_index": arms, "as_of": as_of}


_CN_INDEXES = (
    ("沪深300", "SSE:000300"),
    ("创业板指", "SZSE:399006"),
    ("科创50", "SSE:000688"),
    ("上证指数", "SSE:000001"),
    ("深证成指", "SZSE:399001"),
)
_HK_INDEXES = (
    ("恒生指数", "HKEX:HSI"),
    ("恒生科技", "HKEX:HSTECH"),
)


def _build_listed(db, market: str) -> dict:
    from app.core.database import SessionLocal

    own_db = db is None
    if own_db:
        db = SessionLocal()
    try:
        if market == "cn":
            indexes = [_index_tencent(db, name, symbol) for name, symbol in _CN_INDEXES]
            label, tone, note = _read_ratio(None, "沪深A股")
            arms_index = _arms_index_series(db, "cn", indexes)
        else:
            indexes = [_index_tencent(db, name, symbol) for name, symbol in _HK_INDEXES]
            label, tone, note = "中性", "info", "港股不计算阿姆士和涨跌家数，只看指数。"
            arms_index = _arms_index_series(db, "hk", indexes)
    finally:
        if own_db:
            db.close()
    as_of = None
    for item in indexes:
        if item["history"]:
            as_of = item["history"][-1]["date"]
    return {
        "as_of": as_of,
        "label": label,
        "tone": tone,
        "note": note,
        "breadth": None,
        "vix": None,
        "indexes": indexes,
        "arms_index": arms_index,
    }


def _arms_index_series(db, market: str, indexes: list[dict]) -> dict:
    """Index drawn on the Arms chart. Kept off the price-page tape."""
    name, symbol = _ARMS_INDEX[market]
    found = next((item for item in indexes if item.get("name") == name and item.get("history")), None)
    if found:
        return found
    if market == "us":
        return _index(db, name, symbol)
    return _index_tencent(db, name, symbol)


def _shanghai_now(now: datetime | None = None) -> datetime:
    from zoneinfo import ZoneInfo

    zone = ZoneInfo("Asia/Shanghai")
    if now and now.tzinfo:
        return now.astimezone(zone)
    return datetime.now(zone)


def _new_york_now(now: datetime | None = None) -> datetime:
    from zoneinfo import ZoneInfo

    zone = ZoneInfo("America/New_York")
    if now and now.tzinfo:
        return now.astimezone(zone)
    return datetime.now(zone)


def _previous_weekday(day: date) -> date:
    day = day - timedelta(days=1)
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day


# A-share snapshots, Shanghai clock. The last one is the day's close.
_CN_ARMS_SLOTS = (
    (10 * 60, "1000"),
    (11 * 60 + 40, "1140"),
    (14 * 60 + 30, "1430"),
    (15 * 60 + 30, "1530"),
)
_SNAPSHOT_PHASES = frozenset({"1000", "1140", "1430", "2330"})
_PHASE_RANK = {"1000": 10, "1140": 20, "am": 20, "1430": 30, "2330": 15, "1530": 40, "pm": 50}


def _closes_session(market: str, phase: str) -> bool:
    """The reading that represents the finished cash session for that day."""
    if market == "cn":
        return phase in {"pm", "1530"}
    return phase == "pm"


def _cn_arms_due(local: datetime) -> tuple[date, str]:
    minutes = local.hour * 60 + local.minute
    if local.weekday() < 5:
        reached = [phase for minute, phase in _CN_ARMS_SLOTS if minutes >= minute]
        if reached:
            return local.date(), reached[-1]
    day = local.date() if local.weekday() >= 5 else _previous_weekday(local.date())
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day, "1530"


def _us_2330_due(now: datetime | None) -> tuple[date, str] | None:
    """One extra US snapshot at 23:30 Shanghai, through 00:29."""
    local = _shanghai_now(now)
    minutes = local.hour * 60 + local.minute
    if minutes >= 23 * 60 + 30 and local.weekday() < 5:
        return local.date(), "2330"
    if minutes < 30:
        day = local.date() - timedelta(days=1)
        if day.weekday() < 5:
            return day, "2330"
    return None


def arms_due(market: str, now: datetime | None = None) -> tuple[date, str] | None:
    """Checkpoint to store. None while a US session is printing and 23:30 has not arrived."""
    if market == "hk":
        return None
    if market == "cn":
        return _cn_arms_due(_shanghai_now(now))
    extra = _us_2330_due(now)
    if extra:
        return extra
    local = _new_york_now(now)
    minutes = local.hour * 60 + local.minute
    if local.weekday() < 5 and 9 * 60 + 30 <= minutes < 17 * 60 + 30:
        return None
    if local.weekday() < 5 and minutes >= 17 * 60 + 30:
        return local.date(), "pm"
    day = local.date()
    if local.weekday() < 5:
        day = _previous_weekday(day)
    else:
        while day.weekday() >= 5:
            day -= timedelta(days=1)
    return day, "pm"


def _arms_caption(phase: str) -> str:
    labels = {
        "1000": "10:00 快照。",
        "1140": "11:40 快照。",
        "1430": "14:30 快照。",
        "1530": "15:30 快照。",
        "2330": "23:30 快照。",
        "am": "按上午收盘计算。",
    }
    return labels.get(phase, "按收盘计算。")


def _reading_dict(row) -> dict:
    def num(value):
        return None if value is None else float(value)

    return {
        "universe": row.universe,
        "count": row.count,
        "advancers": row.advancers,
        "decliners": row.decliners,
        "unchanged": row.unchanged,
        "up_ratio": num(row.up_ratio),
        "arms": num(row.arms),
        "median_change": num(row.median_change),
        "strong_up": row.strong_up,
        "strong_down": row.strong_down,
        "above_ma20": num(row.above_ma20),
        "ma_valid": row.ma_valid,
        "ma_total": row.ma_total,
    }


def _remember_breadth_day(db, market: str, day: date, fresh: dict, *, phase: str = "pm", book: str = "legacy") -> None:
    """One chart row per session. Am fills a blank day; pm overwrites that day's point."""
    from decimal import Decimal

    from app.models.entities import BreadthDay

    def dec(value, digits="0.01"):
        if value is None:
            return None
        return Decimal(str(value)).quantize(Decimal(digits))

    advancers = int(fresh.get("advancers") or 0)
    decliners = int(fresh.get("decliners") or 0)
    unchanged = int(fresh.get("unchanged") or 0)
    count = advancers + decliners + unchanged
    breadth = None if not count else round((advancers - decliners) / count * 100, 1)
    up_ratio = fresh.get("up_ratio")
    if up_ratio is None and count:
        up_ratio = round(advancers / count * 100, 1)
    row = (
        db.query(BreadthDay)
        .filter(BreadthDay.market == market, BreadthDay.bar_date == day, BreadthDay.book == book)
        .one_or_none()
    )
    if row is None:
        db.add(
            BreadthDay(
                market=market,
                bar_date=day,
                book=book,
                advancers=advancers,
                decliners=decliners,
                unchanged=unchanged,
                up_ratio=dec(up_ratio),
                breadth=dec(breadth),
                arms=dec(fresh.get("arms")),
                above_ma20=dec(fresh.get("above_ma20")),
            )
        )
        return
    if not _closes_session(market, phase):
        if (
            row.above_ma20 is None
            and fresh.get("above_ma20") is not None
            and (row.advancers, row.decliners, row.unchanged) == (advancers, decliners, unchanged)
            and row.arms == dec(fresh.get("arms"))
        ):
            row.above_ma20 = dec(fresh.get("above_ma20"))
        return
    row.advancers = advancers
    row.decliners = decliners
    row.unchanged = unchanged
    row.up_ratio = dec(up_ratio)
    row.breadth = dec(breadth)
    row.arms = dec(fresh.get("arms"))
    row.above_ma20 = dec(fresh.get("above_ma20"))


def _same_breadth_reading(chart, reading) -> bool:
    return all(
        getattr(chart, field) == getattr(reading, field)
        for field in ("advancers", "decliners", "unchanged", "arms")
    )


def _sync_breadth_days_from_arms(db, market: str) -> None:
    """Pull closed Arms checkpoints into the chart table when a day is still missing."""
    from app.models.entities import ArmsReading, BreadthDay

    have = {
        (row.bar_date, row.book): row
        for row in db.query(BreadthDay).filter(BreadthDay.market == market).all()
    }
    readings = (
        db.query(ArmsReading)
        .filter(ArmsReading.market == market, ArmsReading.book != "legacy")
        .order_by(ArmsReading.bar_date.asc(), ArmsReading.phase.asc())
        .all()
    )
    best: dict[tuple, object] = {}
    for row in readings:
        key = (row.bar_date, row.book or "legacy")
        prior = best.get(key)
        if prior is None or (
            _closes_session(market, row.phase)
            and (
                not _closes_session(market, prior.phase)
                or _PHASE_RANK.get(row.phase, 0) >= _PHASE_RANK.get(prior.phase, 0)
            )
        ):
            best[key] = row
    changed = False
    for (day, book), row in best.items():
        if (day, book) in have:
            chart = have[(day, book)]
            if _same_breadth_reading(chart, row) and chart.above_ma20 != row.above_ma20:
                chart.above_ma20 = row.above_ma20
                changed = True
            continue
        _remember_breadth_day(
            db,
            market,
            day,
            {
                "advancers": row.advancers,
                "decliners": row.decliners,
                "unchanged": row.unchanged,
                "up_ratio": None if row.up_ratio is None else float(row.up_ratio),
                "arms": None if row.arms is None else float(row.arms),
                "above_ma20": None if row.above_ma20 is None else float(row.above_ma20),
            },
            phase=row.phase,
            book=book,
        )
        changed = True
    if changed:
        db.commit()


def _save_arms_reading(db, market: str, day: date, phase: str, fresh: dict):
    from decimal import Decimal

    from app.models.entities import ArmsReading

    def dec(value):
        return None if value is None else Decimal(str(value))

    row = ArmsReading(
        market=market,
        bar_date=day,
        phase=phase,
        count=int(fresh.get("count") or 0),
        advancers=int(fresh.get("advancers") or 0),
        decliners=int(fresh.get("decliners") or 0),
        unchanged=int(fresh.get("unchanged") or 0),
        up_ratio=dec(fresh.get("up_ratio")),
        arms=dec(fresh.get("arms")),
        median_change=dec(fresh.get("median_change")),
        strong_up=None if fresh.get("strong_up") is None else int(fresh["strong_up"]),
        strong_down=None if fresh.get("strong_down") is None else int(fresh["strong_down"]),
        universe=str(fresh.get("universe") or ""),
        above_ma20=dec(fresh.get("above_ma20")),
        book=str(fresh.get("book") or "legacy"),
    )
    db.add(row)
    _remember_breadth_day(db, market, day, fresh, phase=phase, book=row.book)
    db.commit()
    return row


_MA_COVERAGE = 0.9
# Live-list / store-tip floors before % Above MA20 is attempted. Tests may lower these.
_MA_LIST_FLOOR = {"cn": 1000, "us": 8000}
_MA_BOOK_FLOOR = 50
_MA_NARROW_FLOOR = 30
_CN_LIST = "m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23,m:0+t:81+s:2048"
_LISTS = {
    "cn": _CN_LIST,
    "us": "m:105,m:106,m:107",
}


def _is_bse(code: str) -> bool:
    """Beijing Stock Exchange. These codes share Shenzhen's venue number."""
    return code.startswith(("92", "8", "4"))


def _cn_code(symbol: str) -> str:
    text = (symbol or "").strip().lower()
    for prefix in ("sh", "sz", "bj"):
        if text.startswith(prefix):
            return text[len(prefix) :]
    return text


_hs300_cache: tuple[date, frozenset[str]] | None = None


def _hs300_keys_from_frame(frame) -> set[str]:
    keys: set[str] = set()
    code_col = next((name for name in ("成分券代码", "品种代码", "code") if name in getattr(frame, "columns", [])), None)
    if not code_col:
        return keys
    exchange_col = "交易所" if "交易所" in frame.columns else None
    for _, row in frame.iterrows():
        code = str(row.get(code_col) or "").strip().zfill(6)
        if not code.isdigit():
            continue
        exchange = str(row.get(exchange_col) or "") if exchange_col else ""
        if "深圳" in exchange or code.startswith(("0", "3")):
            keys.add(f"sz{code}")
        else:
            keys.add(f"sh{code}")
    return keys


def load_hs300_symbols() -> frozenset[str]:
    """CSI 300 members as store keys (sh600000 / sz000001). Cached for the calendar day."""
    global _hs300_cache
    today = date.today()
    if _hs300_cache and _hs300_cache[0] == today:
        return _hs300_cache[1]
    keys: set[str] = set()
    try:
        import akshare as ak

        try:
            keys = _hs300_keys_from_frame(ak.index_stock_cons_csindex(symbol="000300"))
        except Exception:
            logger.exception("CSI 300 csindex list failed; trying Sina")
            keys = _hs300_keys_from_frame(ak.index_stock_cons(symbol="000300"))
    except Exception:
        logger.exception("CSI 300 constituent list failed")
        if _hs300_cache:
            return _hs300_cache[1]
        return frozenset()
    if not keys:
        logger.warning("CSI 300 constituent list returned no names")
        if _hs300_cache:
            return _hs300_cache[1]
        return frozenset()
    cached = frozenset(keys)
    _hs300_cache = (today, cached)
    return cached


def _cn_store_key(symbol: str, venue: int = -1) -> str:
    text = (symbol or "").strip().lower()
    if text.startswith(("sh", "sz", "bj")):
        return text
    code = _cn_code(text)
    if not code:
        return ""
    if venue == 1 or code.startswith(("6", "9")):
        return f"sh{code}"
    if venue == 2 or _is_bse(code):
        return f"bj{code}"
    return f"sz{code}"


def _quote_books(market: str, venue: int, symbol: str = "") -> list[str]:
    """Which Arms books a printed name belongs to."""
    if market == "cn":
        books = ["cn_all"]
        code = _cn_code(symbol)
        if code.startswith(("688", "689")):
            books.append("cn_star")
        elif code.startswith(("300", "301")):
            books.append("cn_cyb")
        key = _cn_store_key(symbol, venue)
        if key and key in load_hs300_symbols():
            books.append("cn_hs300")
        return books
    books = ["us_all"]
    if venue == 105:
        books.append("nyse")
    elif venue == 106:
        books.append("nasdaq")
    return books


def _live_prices(market: str) -> list[dict]:
    """Names that traded today, with the latest print. Lunch still shows the morning print."""
    url = "https://push2.eastmoney.com/api/qt/clist/get"
    fs = _LISTS.get(market)
    if not fs:
        return []
    page_size = 100

    def page(pn: int) -> dict:
        try:
            text = _request_text(
                url,
                params={
                    "pn": str(pn),
                    "pz": str(page_size),
                    "po": "1",
                    "np": "1",
                    "fltt": "2",
                    "invt": "2",
                    "fid": "f12",
                    "fs": fs,
                    "fields": "f2,f5,f6,f12,f13,f15,f16,f17,f18",
                },
                encoding="utf-8",
                timeout=8,
            )
            return json.loads(text).get("data") or {}
        except Exception:
            return {}

    first = page(1)
    rows = list(first.get("diff") or [])
    if isinstance(rows, dict):
        rows = list(rows.values())
    try:
        total = int(first.get("total") or 0)
    except (TypeError, ValueError):
        return []
    pages = max(1, (total + page_size - 1) // page_size)
    if pages > 1:
        with ThreadPoolExecutor(max_workers=8) as pool:
            for batch in pool.map(page, range(2, min(pages, 160) + 1)):
                diff = batch.get("diff") or []
                if isinstance(diff, dict):
                    diff = list(diff.values())
                rows.extend(diff)
    prices: list[dict] = []
    seen: set[str] = set()
    for row in rows:
        code = str(row.get("f12") or "").strip().upper()
        if not code or code in seen:
            continue
        raw_venue = row.get("f13")
        try:
            venue = int(float(raw_venue)) if raw_venue not in (None, "") else -1
            price = float(row.get("f2"))
            volume = float(row.get("f5") or 0)
        except (TypeError, ValueError):
            continue
        if price <= 0 or volume <= 0:
            continue
        if market == "cn" and _is_bse(code):
            venue = 2
        elif market == "cn" and venue not in {0, 1}:
            if code.startswith(("6", "9")):
                venue = 1
            elif code.startswith(("0", "3")):
                venue = 0
            else:
                continue
        if market == "us" and venue not in {105, 106, 107}:
            continue
        seen.add(code)
        try:
            amount = float(row.get("f6") or 0)
        except (TypeError, ValueError):
            amount = 0.0
        try:
            prev_close = float(row.get("f18") or 0)
        except (TypeError, ValueError):
            prev_close = 0.0
        if market == "cn":
            prefix = "sh" if venue == 1 else "bj" if venue == 2 else "sz"
            symbol = f"{prefix}{code}"
            # Eastmoney counts A-share volume in lots of 100 shares.
            volume *= 100
        else:
            symbol = code
        prices.append(
            {
                "symbol": symbol,
                "code": code,
                "venue": venue,
                "price": price,
                "open": _price(row.get("f17")),
                "high": _price(row.get("f15")),
                "low": _price(row.get("f16")),
                "volume": volume,
                "amount": amount if market == "cn" and amount > 0 else None,
                "prev_close": prev_close if prev_close > 0 else None,
            }
        )
    if market == "cn" and len(prices) < 1000:
        return _cn_sina_prices()
    if market == "us" and len(prices) < 8000:
        logger.warning("US Eastmoney live list is short (%s names); using Sina", len(prices))
        return _us_sina_prices()
    return prices


def _us_sina_prices() -> list[dict]:
    """US prints when the Eastmoney list is empty or short. Same shape as `_live_prices`."""
    prices: list[dict] = []
    for item in _sina_us_listings():
        row = item["row"]
        try:
            price = float(row.get("price"))
            volume = float(row.get("volume") or 0)
        except (TypeError, ValueError):
            continue
        if price <= 0 or volume <= 0:
            continue
        try:
            prev_close = float(row.get("preclose") or 0)
        except (TypeError, ValueError):
            prev_close = 0.0
        prices.append(
            {
                "symbol": item["code"],
                "code": item["code"],
                "venue": item["venue"],
                "price": price,
                "open": _price(row.get("open")),
                "high": _price(row.get("high")),
                "low": _price(row.get("low")),
                "volume": volume,
                "amount": None,
                "prev_close": prev_close if prev_close > 0 else None,
            }
        )
    return prices


def _cn_sina_prices() -> list[dict]:
    """A-share prints when the Eastmoney list is short. Same shape as `_live_prices`.
    Sina's ticktime is only a clock, so the last trade is the current session's print.
    `settlement` is the forward-adjusted previous close.
    """
    prices: list[dict] = []
    seen: set[str] = set()
    for item in _sina_pages(_sina_cn_page, 80, 80):
        symbol = str(item.get("symbol") or "").strip().lower()
        code = str(item.get("code") or "").strip().upper()
        if not symbol or not code or code in seen:
            continue
        try:
            price = float(item.get("trade") or 0)
            volume = float(item.get("volume") or 0)
        except (TypeError, ValueError):
            continue
        if price <= 0 or volume <= 0:
            continue
        if symbol.startswith("sh"):
            venue = 1
        elif symbol.startswith("sz"):
            venue = 0
        elif symbol.startswith("bj") or _is_bse(code):
            venue = 2
        else:
            continue
        seen.add(code)
        try:
            amount = float(item.get("amount") or 0)
        except (TypeError, ValueError):
            amount = 0.0
        try:
            prev_close = float(item.get("settlement") or 0)
        except (TypeError, ValueError):
            prev_close = 0.0
        prices.append(
            {
                "symbol": symbol,
                "code": code,
                "venue": venue,
                "price": price,
                "open": _price(item.get("open")),
                "high": _price(item.get("high")),
                "low": _price(item.get("low")),
                "volume": volume,
                "amount": amount if amount > 0 else None,
                "prev_close": prev_close if prev_close > 0 else None,
            }
        )
    return prices


def _us_eastmoney_klines(code: str, venue: int, through: date) -> list[tuple[str, float]]:
    """Daily closes on or before `through` from Eastmoney (raw, same list as the quote)."""
    try:
        text = _request_text(
            "https://push2his.eastmoney.com/api/qt/stock/kline/get",
            params={
                "secid": f"{venue}.{code}",
                "klt": "101",
                "fqt": "0",
                "beg": (through - timedelta(days=70)).strftime("%Y%m%d"),
                "end": through.strftime("%Y%m%d"),
                "fields1": "f1,f2,f3,f4,f5,f6",
                "fields2": "f51,f53",
            },
            referer="https://quote.eastmoney.com/",
            encoding="utf-8",
            timeout=8,
        )
        klines = ((json.loads(text).get("data") or {}).get("klines")) or []
    except Exception:
        return []
    limit = through.isoformat()
    closes: list[tuple[str, float]] = []
    for row in klines:
        parts = str(row).split(",")
        if len(parts) < 2 or parts[0] > limit:
            continue
        try:
            price = float(parts[1])
        except ValueError:
            continue
        if price > 0:
            closes.append((parts[0], price))
    return closes


def _us_sina_klines(code: str, through: date) -> list[tuple[str, float]]:
    """Unadjusted US closes from Sina when Eastmoney history is blocked."""
    try:
        import akshare as ak

        frame = ak.stock_us_daily(symbol=code, adjust="")
    except Exception:
        return []
    if frame is None or getattr(frame, "empty", True):
        return []
    limit = through.isoformat()
    closes: list[tuple[str, float]] = []
    for row in frame.itertuples(index=False):
        try:
            day = str(getattr(row, "date"))[:10]
            price = float(getattr(row, "close"))
        except (TypeError, ValueError, AttributeError):
            continue
        if day > limit or price <= 0:
            continue
        closes.append((day, price))
    return closes


_us_eastmoney_hist_down_until = 0.0


def _us_klines(code: str, venue: int, through: date) -> list[tuple[str, float]]:
    """Daily closes on or before `through`. Eastmoney first; Sina when that feed is down."""
    global _us_eastmoney_hist_down_until
    if time.time() >= _us_eastmoney_hist_down_until:
        closes = _us_eastmoney_klines(code, int(venue or 0), through)
        if closes:
            return closes
        for candidate in (105, 106, 107):
            if candidate == int(venue or 0):
                continue
            closes = _us_eastmoney_klines(code, candidate, through)
            if closes:
                return closes
        # Empty responses / connection resets usually mean the his feed is rate-limited.
        _us_eastmoney_hist_down_until = time.time() + 600
    return _us_sina_klines(code, through)


def _us_anchor_sum(code: str, venue: int, through: date) -> float | None:
    """Sum of the 19 completed US closes on or before `through`. Raw prices, same list as the quote."""
    closes = [price for _day, price in _us_klines(code, venue, through)]
    if len(closes) < 19:
        return None
    return sum(closes[-19:])


def _us_session_close_and_anchor(
    code: str, venue: int, day: date
) -> tuple[float, float, int] | None:
    """Session close on `day` plus the sum of the prior 19 closes."""
    tip = day.isoformat()
    closes = _us_klines(code, int(venue or 0), day)
    if len(closes) < 20 or closes[-1][0] != tip:
        return None
    return closes[-1][1], sum(price for _day, price in closes[-20:-1]), int(venue or 0)


def _us_history_ma20_inputs(db, day: date) -> tuple[list[dict], dict[str, float]]:
    """Rebuild tip closes and 19-day anchors when the bar store never caught that session."""
    from app.models.entities import MarketSymbol
    from app.services import market_bars

    # Prefer a fresh list so venue codes match the quote books.
    live = _live_prices("us")
    if len(live) >= _MA_LIST_FLOOR.get("us", 8000):
        names = [(item["symbol"], int(item["venue"])) for item in live]
    else:
        names = [
            (symbol, int(venue or 0))
            for symbol, venue in (
                db.query(MarketSymbol.symbol, MarketSymbol.venue)
                .filter(MarketSymbol.market == "us", MarketSymbol.fetch_state == "ok")
                .all()
            )
        ]
    prices: list[dict] = []
    stored: dict[str, float] = {}
    done = 0
    total = len(names)

    def one(row: tuple[str, int]) -> tuple[str, int, tuple[float, float, int] | None]:
        symbol, venue = row
        return symbol, venue, _us_session_close_and_anchor(symbol, venue, day)

    # Sina full-history downloads are heavy; keep this low when Eastmoney is down.
    with ThreadPoolExecutor(max_workers=4) as pool:
        for symbol, venue, pair in pool.map(one, names):
            done += 1
            if done % 200 == 0 or done == total:
                logger.warning(
                    "close ma20 history %s %s/%s tips=%s",
                    day.isoformat(),
                    done,
                    total,
                    len(prices),
                )
            if pair is None:
                continue
            close, anchor, resolved_venue = pair
            prices.append(
                {
                    "symbol": symbol,
                    "code": symbol,
                    "venue": resolved_venue or venue,
                    "price": close,
                    # Close-only tip: repeat close so MySQL upsert keeps open/high/low columns.
                    "open": close,
                    "high": close,
                    "low": close,
                    "volume": 1,
                    "amount": None,
                    "prev_close": None,
                }
            )
            stored[symbol] = anchor
    if prices:
        try:
            market_bars.append_session(db, "us", day, prices)
        except Exception:
            logger.exception("history tip append failed for us %s", day.isoformat())
            db.rollback()
    return prices, stored


def _anchor_sum(code: str, through: date) -> float | None:
    """Sum of the 19 completed closes on or before `through`. Today's bar is not in the daily file yet."""
    closes = [price for day, price, _volume in _sina_closes(code) if day <= through.isoformat() and price > 0]
    if len(closes) < 19:
        return None
    return sum(closes[-19:])


def _was_session(market: str, day: date) -> bool:
    """A weekday holiday still shows the previous close, which must not be stored as a new bar."""
    try:
        import exchange_calendars as xcals

        return bool(xcals.get_calendar({"us": "XNYS", "cn": "XSHG"}[market]).is_session(day.isoformat()))
    except Exception:
        return day.weekday() < 5


def _bar_store_sums(db, market: str, day: date, phase: str, prices: list[dict]) -> dict[str, float] | None:
    """19-close sums from the stored full-market bars, keyed like `prices`.

    The close snapshot is added to the store first. None while the store covers
    too few names, so the caller falls back to one request per name.
    """
    from app.services import market_bars

    try:
        if _closes_session(market, phase) and arms_due(market) == (day, phase) and _was_session(market, day):
            market_bars.append_session(db, market, day, prices)
        sums = market_bars.close_sums(db, market, day)
    except Exception:
        logger.exception("bar store read failed for %s %s", market, day.isoformat())
        db.rollback()
        return None
    found: dict[str, float] = {}
    for item in prices:
        total = sums.get(market_bars.store_key(market, item["symbol"]))
        if total is not None:
            found[item["symbol"]] = total
    if len(found) < len(prices) * _MA_COVERAGE:
        return None
    return found


def _fill_above_ma20(market: str, day: date, phase: str) -> None:
    """Per-book share of names above their own MA20. Written only at 90% coverage."""
    from decimal import Decimal

    from app.core.database import SessionLocal
    from app.models.entities import ArmsReading, BreadthDay, MaAnchor
    from app.services import market_bars

    if market not in _LISTS:
        return
    through = _previous_weekday(day)
    due_now = arms_due(market) == (day, phase)
    minimum = _MA_LIST_FLOOR.get(market, 8000)
    db = SessionLocal()
    try:
        wanted = {key for key, _label, _pair in _compute_books(market)}
        existing = (
            db.query(ArmsReading.book, ArmsReading.above_ma20)
            .filter(
                ArmsReading.market == market,
                ArmsReading.bar_date == day,
                ArmsReading.phase == phase,
                ArmsReading.book.in_(wanted),
            )
            .all()
        )
        if wanted and {row.book for row in existing} >= wanted and all(row.above_ma20 is not None for row in existing):
            return
        history_ready = False
        # Prefer stored tip closes for historical days. Live prints only match the
        # current due session; using them for an older Arms day invents a false %.
        store_prices = market_bars.session_prices(db, market, day)
        if len(store_prices) >= minimum:
            prices = store_prices
            logger.warning(
                "close ma20 %s %s using store tips %s",
                market,
                day.isoformat(),
                len(prices),
            )
        elif due_now:
            prices = _live_prices(market)
            # Persist the finished tip even when the live list is too thin for MA20.
            # US Eastmoney often returns 0 names and Sina is slow; skipping append here
            # left market_bar stuck for days while Arms rows still got written.
            if prices and _closes_session(market, phase) and _was_session(market, day):
                try:
                    written = market_bars.append_session(db, market, day, prices)
                    if written:
                        logger.warning(
                            "close append %s %s wrote %s tips (list=%s)",
                            market,
                            day.isoformat(),
                            written,
                            len(prices),
                        )
                except Exception:
                    logger.exception("close append failed for %s %s", market, day.isoformat())
                    db.rollback()
            if len(prices) < minimum:
                logger.warning(
                    "close ma20 skipped for %s %s: live list %s < %s",
                    market,
                    day.isoformat(),
                    len(prices),
                    minimum,
                )
                return
        else:
            if market != "us":
                logger.warning(
                    "close ma20 skipped for %s %s: store tips %s < %s (not live due)",
                    market,
                    day.isoformat(),
                    len(store_prices),
                    minimum,
                )
                return
            logger.warning(
                "close ma20 %s %s store tips %s < %s; rebuilding from history feeds",
                market,
                day.isoformat(),
                len(store_prices),
                minimum,
            )
            prices, stored = _us_history_ma20_inputs(db, day)
            if len(prices) < minimum:
                logger.warning(
                    "close ma20 skipped for %s %s: kline tips %s < %s",
                    market,
                    day.isoformat(),
                    len(prices),
                    minimum,
                )
                return
            history_ready = True
        if not history_ready:
            stored = _bar_store_sums(db, market, day, phase, prices)
            from_store = stored is not None
            if not from_store:
                # Keep other through_date rows so a historical retry does not wipe the live cache.
                stored = {
                    row.symbol: float(row.close_sum)
                    for row in db.query(MaAnchor)
                    .filter(MaAnchor.market == market, MaAnchor.through_date == through)
                    .all()
                }
            # Stored bars already cover the market, so no name is requested one by one.
            missing = [] if from_store else [item for item in prices if item["symbol"] not in stored]

            def anchor(item: dict) -> tuple[str, float | None]:
                if market == "cn":
                    return item["symbol"], _anchor_sum(item["symbol"], through)
                return item["symbol"], _us_anchor_sum(item["code"], item["venue"], through)

            def remember(found: list[tuple[str, float]]) -> None:
                if not found:
                    return
                db.add_all(
                    [
                        MaAnchor(market=market, symbol=symbol, through_date=through, close_sum=Decimal(str(round(total, 4))))
                        for symbol, total in found
                    ]
                )
                db.commit()
                stored.update(found)

            def fetch(items: list[dict]) -> None:
                found: list[tuple[str, float]] = []
                with ThreadPoolExecutor(max_workers=16) as pool:
                    for symbol, total in pool.map(anchor, items):
                        if total is None:
                            continue
                        found.append((symbol, total))
                        if len(found) >= 250:
                            remember(found)
                            found = []
                remember(found)

            if missing:
                fetch(missing)
                missing = [item for item in prices if item["symbol"] not in stored]
                if missing and len(stored) >= len(prices) * 0.5:
                    fetch(missing)
        buckets = {
            key: {"above": 0, "valid": 0, "total": 0}
            for key, _label, _pair in _compute_books(market)
        }
        for item in prices:
            total = stored.get(item["symbol"])
            above = total is not None and item["price"] > (total + item["price"]) / 20
            for book in _quote_books(market, item["venue"], item.get("symbol") or ""):
                slot = buckets.get(book)
                if slot is None:
                    continue
                slot["total"] += 1
                if total is None:
                    continue
                slot["valid"] += 1
                if above:
                    slot["above"] += 1
        for book, slot in buckets.items():
            row = (
                db.query(ArmsReading)
                .filter(
                    ArmsReading.market == market,
                    ArmsReading.bar_date == day,
                    ArmsReading.phase == phase,
                    ArmsReading.book == book,
                )
                .one_or_none()
            )
            if row is None:
                continue
            # Smaller boards (STAR / ChiNext / CSI 300) only need half coverage.
            floor = _MA_NARROW_FLOOR if book in {"cn_star", "cn_cyb", "cn_hs300"} else _MA_BOOK_FLOOR
            covered = slot["total"] > 0 and slot["valid"] >= floor and slot["valid"] >= slot["total"] * _MA_COVERAGE
            if not covered:
                continue
            row.ma_valid = slot["valid"]
            row.ma_total = slot["total"]
            if row.above_ma20 is None:
                row.above_ma20 = Decimal(str(round(slot["above"] / slot["valid"] * 100, 1)))
            chart = (
                db.query(BreadthDay)
                .filter(BreadthDay.market == market, BreadthDay.bar_date == day, BreadthDay.book == book)
                .one_or_none()
            )
            if chart is not None and row.above_ma20 is not None:
                _remember_breadth_day(db, market, day, _reading_dict(row), phase=phase, book=book)
        db.commit()
    finally:
        db.close()


_ma20_running: set[str] = set()


def _incomplete_ma20_days(market: str, *, limit: int = 10) -> list[tuple[date, str]]:
    """Recent pm Arms checkpoints that still lack above_ma20 on any compute book."""
    from app.core.database import SessionLocal
    from app.models.entities import ArmsReading

    wanted = {key for key, _label, _pair in _compute_books(market)}
    if not wanted:
        return []
    db = SessionLocal()
    try:
        rows = (
            db.query(ArmsReading.bar_date, ArmsReading.phase, ArmsReading.above_ma20)
            .filter(
                ArmsReading.market == market,
                ArmsReading.book.in_(wanted),
                ArmsReading.phase.in_(["pm", "1530"]),
            )
            .order_by(ArmsReading.bar_date.desc())
            .limit(limit * max(len(wanted), 1))
            .all()
        )
    finally:
        db.close()
    by_day: dict[date, list] = {}
    for day, phase, above in rows:
        by_day.setdefault(day, []).append((phase, above))
    incomplete: list[tuple[date, str]] = []
    for day in sorted(by_day.keys(), reverse=True):
        cells = by_day[day]
        if any(value is None for _phase, value in cells):
            phase = "1530" if any(item[0] == "1530" for item in cells) else "pm"
            incomplete.append((day, phase))
        if len(incomplete) >= limit:
            break
    incomplete.reverse()
    return incomplete


def _schedule_above_ma20(market: str, day: date | None = None, phase: str | None = None) -> None:
    """Fill MA20 for the requested day and any recent incomplete Arms checkpoints."""
    if market in _ma20_running:
        return
    _ma20_running.add(market)

    def work() -> None:
        try:
            ordered: list[tuple[date, str]] = []
            due = arms_due(market)
            if due:
                ordered.append(due)
            if day is not None and phase is not None:
                target = (day, phase)
                if target not in ordered:
                    ordered.append(target)
            for item in _incomplete_ma20_days(market):
                if item not in ordered:
                    ordered.append(item)
            for session_day, session_phase in ordered:
                _fill_above_ma20(market, session_day, session_phase)
        finally:
            _ma20_running.discard(market)

    threading.Thread(target=work, daemon=True, name=f"{market}-above-ma20").start()


_BOOKS = {
    "us": (
        ("us_all", "全市场", ""),
        ("nyse", "纽交所", "标普 500"),
        ("nasdaq", "纳斯达克", "纳斯达克 100"),
    ),
    "cn": (
        ("cn_all", "全市场", ""),
        ("cn_star", "科创板", "科创50"),
        ("cn_cyb", "创业板", "创业板指"),
    ),
}
# Computed with the heroes and attached on cn_all as `narrow`; not a price-page card.
_CN_EXTRA_BOOKS = (("cn_hs300", "沪深300", "沪深300"),)
_NARROW_OF = {"cn_all": "cn_hs300"}


def _compute_books(market: str) -> tuple[tuple[str, str, str], ...]:
    books = _BOOKS.get(market) or ()
    if market == "cn":
        return books + _CN_EXTRA_BOOKS
    return books


def _default_book(market: str) -> str:
    books = _BOOKS.get(market) or ()
    return books[0][0] if books else ""


def _book_meta(book: str) -> tuple[str, str]:
    for books in _BOOKS.values():
        for key, label, pair in books:
            if key == book:
                return label, pair
    for key, label, pair in _CN_EXTRA_BOOKS:
        if key == book:
            return label, pair
    return book, ""


def _clist_page(fs: str, fields: str, page: int) -> dict | None:
    try:
        text = _request_text(
            "https://push2.eastmoney.com/api/qt/clist/get",
            params={
                "pn": str(page),
                "pz": "100",
                "po": "1",
                "np": "1",
                "fltt": "2",
                "invt": "2",
                "fid": "f12",
                "fs": fs,
                "fields": fields,
            },
            referer="https://quote.eastmoney.com/",
            encoding="utf-8",
            timeout=12,
        )
        return json.loads(text).get("data") or {}
    except (OSError, json.JSONDecodeError):
        return None


def _clist_rows(fs: str, fields: str) -> list[dict]:
    """One page at a time. A failed page is skipped after three tries so a short prefix is not stored as the whole list."""
    rows: list[dict] = []
    total = None
    misses = 0
    page = 1
    while page <= 160:
        data = None
        for _attempt in range(3):
            data = _clist_page(fs, fields, page)
            if data:
                break
            time.sleep(1.5)
        if not data:
            misses += 1
            if total is None or misses >= 3:
                break
            page += 1
            continue
        if total is None:
            try:
                total = int(data.get("total") or 0)
            except (TypeError, ValueError):
                total = 0
        batch = data.get("diff") or []
        if isinstance(batch, dict):
            batch = list(batch.values())
        if not batch:
            if total and len(rows) < total:
                misses += 1
                if misses >= 3:
                    break
                page += 1
                continue
            break
        misses = 0
        rows.extend(batch)
        if total and len(rows) >= total:
            break
        if len(batch) < 100 and (not total or len(rows) >= total):
            break
        page += 1
        time.sleep(0.35)
    return rows


def _change_and_size(row: dict, amount: bool) -> tuple[float, float, float] | None:
    try:
        if "f3" in row:
            change = float(row.get("f3"))
            volume = float(row.get("f5") or 0)
            size = float(row.get("f6") or 0) if amount else volume
        else:
            raw_change = row.get("chg")
            if raw_change in (None, ""):
                raw_change = row.get("changepercent")
            change = float(raw_change)
            volume = float(row.get("volume") or 0)
            turnover = float(row.get("amount") or 0)
            size = turnover if amount and turnover > 0 else volume
    except (TypeError, ValueError):
        return None
    return change, volume, size


def _tally_rows(rows: list[dict], *, amount: bool, label: str) -> dict | None:
    up = down = flat = 0
    up_size = down_size = 0.0
    for row in rows:
        parsed = _change_and_size(row, amount)
        if parsed is None:
            continue
        change, volume, size = parsed
        if volume <= 0:
            continue
        if change > 0:
            up += 1
            up_size += size
        elif change < 0:
            down += 1
            down_size += size
        else:
            flat += 1
    return _breadth_payload(label, up, down, flat, _arms_value(up, down, up_size, down_size), minimum=80)


_SINA_US_LIST = (
    "https://stock.finance.sina.com.cn/usstock/api/jsonp.php/"
    "IO.XSRV2.CallbackList/US_CategoryService.getList"
)
_SINA_CN_LIST = (
    "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
    "Market_Center.getHQNodeData"
)


def _sina_us_page(page: int) -> list[dict]:
    """One page of the Sina US list. The body is JSONP, sometimes preceded by a redirect stub."""
    text = _request_text(
        _SINA_US_LIST,
        params={"page": str(page), "num": "20", "sort": "", "asc": "0", "market": "", "id": ""},
        referer="https://finance.sina.com.cn/",
        encoding="utf-8",
        timeout=8,
    )
    match = re.search(r"\((\{.*\})\)", text, flags=re.DOTALL)
    if not match:
        return []
    payload = json.loads(match.group(1))
    rows = payload.get("data") if isinstance(payload, dict) else None
    return [row for row in rows or [] if isinstance(row, dict)]


def _sina_cn_page(page: int) -> list[dict]:
    """One page of Sina's Shanghai and Shenzhen A-share list, including Beijing names."""
    text = _request_text(
        _SINA_CN_LIST,
        params={"page": str(page), "num": "80", "sort": "symbol", "asc": "1", "node": "hs_a"},
        referer="https://finance.sina.com.cn/",
        encoding="utf-8",
        timeout=8,
    )
    rows = json.loads(text)
    return [row for row in rows or [] if isinstance(row, dict)]


def _sina_pages(fetch, page_size: int, limit: int) -> list[dict]:
    rows: list[dict] = []
    for page in range(1, limit + 1):
        try:
            batch = fetch(page)
        except Exception:
            time.sleep(2)
            try:
                batch = fetch(page)
            except Exception:
                break
        if not batch:
            break
        rows.extend(batch)
        if len(batch) < page_size:
            break
        time.sleep(0.5)
    return rows


def _eastmoney_us_venue(market: str) -> int:
    """Sina's exchange name to the Eastmoney market id used by the saved books.

    105 is Nasdaq and 106 is NYSE. The stored book keys follow those ids.
    """
    text = market.upper()
    if "NASDAQ" in text:
        return 105
    if "NYSE" in text:
        return 106
    if "AMEX" in text or "ARCA" in text:
        return 107
    return 0


def _sina_us_listings() -> list[dict]:
    """Every Sina US name, with the Eastmoney venue id. Empty when the list is short."""
    try:
        text = _request_text(
            _SINA_US_LIST,
            params={"page": "1", "num": "20", "sort": "", "asc": "0", "market": "", "id": ""},
            referer="https://finance.sina.com.cn/",
            encoding="utf-8",
            timeout=12,
        )
        match = re.search(r"\((\{.*\})\)", text, flags=re.DOTALL)
        payload = json.loads(match.group(1)) if match else {}
    except Exception:
        return []
    try:
        count = int(payload.get("count") or 0)
    except (TypeError, ValueError):
        count = 0
    pages = max(1, (count + 19) // 20) if count else 1
    rows = [row for row in payload.get("data") or [] if isinstance(row, dict)]

    def load(page: int) -> list[dict]:
        try:
            return _sina_us_page(page)
        except Exception:
            time.sleep(0.8)
            try:
                return _sina_us_page(page)
            except Exception:
                return []

    if pages > 1:
        with ThreadPoolExecutor(max_workers=8) as pool:
            for batch in pool.map(load, range(2, min(pages, 1200) + 1)):
                rows.extend(batch)
    listings = []
    seen: set[str] = set()
    for item in rows:
        code = str(item.get("symbol") or "").strip().upper()
        if not code or code in seen:
            continue
        venue = _eastmoney_us_venue(str(item.get("market") or ""))
        if venue not in {105, 106, 107}:
            continue
        seen.add(code)
        listings.append({"code": code, "venue": venue, "row": item})
    if len(listings) < 8000:
        logger.warning("Sina US list is short (%s names)", len(listings))
        return []
    return listings


def _scan_us_sina() -> dict[str, list]:
    groups = {"us_all": [], "nyse": [], "nasdaq": []}
    for item in _sina_us_listings():
        row = item["row"]
        groups["us_all"].append(row)
        if item["venue"] == 105:
            groups["nyse"].append(row)
        elif item["venue"] == 106:
            groups["nasdaq"].append(row)
    if len(groups["us_all"]) < 8000 or not groups["nyse"] or not groups["nasdaq"]:
        return {"us_all": [], "nyse": [], "nasdaq": []}
    return groups


def _scan_us_groups() -> dict[str, list]:
    rows = _clist_rows("m:105,m:106,m:107", "f3,f5,f13")
    groups = {"us_all": [], "nyse": [], "nasdaq": []}
    for row in rows:
        groups["us_all"].append(row)
        try:
            venue = int(float(row.get("f13") or 0))
        except (TypeError, ValueError):
            venue = 0
        if venue == 105:
            groups["nyse"].append(row)
        elif venue == 106:
            groups["nasdaq"].append(row)
    if len(groups["us_all"]) < 8000 or not groups["nyse"] or not groups["nasdaq"]:
        logger.warning("US Eastmoney list is short (%s names); using Sina", len(groups["us_all"]))
        return _scan_us_sina()
    return groups


def _scan_cn_sina() -> list[dict]:
    rows = []
    for item in _sina_pages(_sina_cn_page, 80, 80):
        change = item.get("changepercent")
        rows.append(
            {
                "symbol": item.get("symbol") or "",
                "code": item.get("code") or "",
                "chg": change,
                "volume": item.get("volume") or 0,
                "amount": item.get("amount") or 0,
            }
        )
    return rows


def _scan_cn_groups() -> dict[str, list]:
    rows = _clist_rows(_CN_LIST, "f3,f5,f6,f12,f13")
    if len(rows) < 1000:
        rows = _scan_cn_sina()
    hs300 = load_hs300_symbols()
    groups: dict[str, list] = {key: [] for key, _label, _pair in _compute_books("cn")}
    for row in rows:
        code = str(row.get("f12") or row.get("code") or "").strip()
        symbol = str(row.get("symbol") or "").strip().lower()
        if not code and symbol:
            code = _cn_code(symbol)
        if _is_bse(code):
            continue
        raw_venue = row.get("f13")
        try:
            venue = int(float(raw_venue)) if raw_venue not in (None, "") else -1
        except (TypeError, ValueError):
            venue = -1
        if venue not in {0, 1}:
            if code.startswith(("6", "9")) or symbol.startswith("sh"):
                venue = 1
            elif code.startswith(("0", "3")) or symbol.startswith("sz"):
                venue = 0
        store = _cn_store_key(symbol or code, venue)
        groups["cn_all"].append(row)
        if code.startswith(("688", "689")):
            groups["cn_star"].append(row)
        elif code.startswith(("300", "301")):
            groups["cn_cyb"].append(row)
        if store in hs300:
            groups["cn_hs300"].append(row)
    return groups


_book_cache: dict[str, tuple[float, list]] = {}
_book_tallies: dict[str, dict[str, dict]] = {}
_scan_threads: dict[str, threading.Thread] = {}
_scan_lock = threading.Lock()


def _decorate_book(payload: dict, key: str, label: str, pair: str) -> dict:
    payload = dict(payload)
    payload["book"] = key
    payload["key"] = key
    payload["pair"] = pair
    payload["universe"] = f"{label} {payload['count']} 家"
    return payload


def _store_books(market: str, groups: dict[str, list]) -> list[dict]:
    amount = market == "cn"
    due = arms_due(market)
    session_day = due[0] if due else (_shanghai_now() if market == "cn" else _new_york_now()).date()
    phase = due[1] if due else "live"
    tallies: dict[str, dict] = {}
    for key, label, pair in _compute_books(market):
        payload = _tally_rows(groups.get(key) or [], amount=amount, label=label)
        if not payload:
            continue
        tallies[key] = {
            **_decorate_book(payload, key, label, pair),
            "session_date": session_day.isoformat(),
            "phase": phase,
        }
    books = []
    for key, label, pair in _BOOKS[market]:
        payload = tallies.get(key)
        if not payload:
            continue
        item = dict(payload)
        narrow_key = _NARROW_OF.get(key)
        if narrow_key and narrow_key in tallies:
            item["narrow_key"] = narrow_key
            item["narrow"] = dict(tallies[narrow_key])
        books.append(item)
    _book_tallies[market] = tallies
    if books:
        _book_cache[market] = (time.time(), books)
    return books


def _all_book_payloads(market: str) -> list[dict]:
    """Hero books plus extras (e.g. CSI 300), for writing Arms checkpoints."""
    tallies = _book_tallies.get(market) or {}
    if tallies:
        return list(tallies.values())
    return list(scan_market_books(market))


def _fill_book_cache(market: str) -> None:
    try:
        if market == "cn":
            # Warm the CSI 300 set in this worker before the list scan uses it.
            warmed = load_hs300_symbols()
            logger.warning("breadth scan cn: CSI 300 names cached=%s", len(warmed))
        groups = _scan_us_groups() if market == "us" else _scan_cn_groups()
        if market == "cn":
            logger.warning(
                "breadth scan cn groups: %s",
                {key: len(rows) for key, rows in groups.items()},
            )
        books = _store_books(market, groups)
        if market == "cn":
            logger.warning(
                "breadth scan cn books: %s",
                [
                    (
                        item.get("key"),
                        item.get("count"),
                        item.get("narrow_key"),
                        (item.get("narrow") or {}).get("count"),
                    )
                    for item in books
                ],
            )
    finally:
        with _scan_lock:
            _scan_threads.pop(market, None)


def scan_market_books(market: str) -> list[dict]:
    """Return the cached split. A cold or stale cache starts one sequential scan and does not wait on it."""
    if market not in _BOOKS:
        return []
    now = time.time()
    cached = _book_cache.get(market)
    # Full-A without CSI 300 means the last scan missed the constituent list — refresh.
    stale_narrow = (
        market == "cn"
        and cached
        and any(item.get("key") == "cn_all" and not item.get("narrow") for item in cached[1])
    )
    if cached and now - cached[0] < _LIVE_BREADTH_SECONDS and not stale_narrow:
        return cached[1]
    with _scan_lock:
        if market not in _scan_threads:
            thread = threading.Thread(target=_fill_book_cache, args=(market,), daemon=True, name=f"breadth-{market}")
            _scan_threads[market] = thread
            thread.start()
    return cached[1] if cached and not stale_narrow else (cached[1] if cached else [])


def scan_pending(market: str) -> bool:
    return market in _scan_threads


_arms_compute_lock = threading.Lock()


def _public_reading(row) -> dict:
    data = _reading_dict(row)
    label, pair = _book_meta(getattr(row, "book", "") or "")
    data["key"] = getattr(row, "book", "") or ""
    data["pair"] = pair
    data["session_date"] = row.bar_date.isoformat() if row.bar_date else None
    data["phase"] = row.phase or ""
    if label and data.get("count"):
        data["universe"] = f"{label} {data['count']} 家"
    return data


def ensure_arms_reading(market: str, now: datetime | None = None):
    """Return the full-market close, plus the other books saved at the same checkpoint."""
    from app.core.database import SessionLocal
    from app.models.entities import ArmsReading
    from app.services.bars import cash_session_closed, remember_breadth
    from app.services.ledger import us_equity_session_date

    if market == "hk":
        return None, "", []
    db = SessionLocal()
    try:
        due = arms_due(market, now)
        rows = []
        if due:
            day, phase = due
            wanted = {key for key, _label, _pair in _compute_books(market)}

            def saved():
                return (
                    db.query(ArmsReading)
                    .filter(
                        ArmsReading.market == market,
                        ArmsReading.bar_date == day,
                        ArmsReading.phase == phase,
                        ArmsReading.book.in_(wanted),
                    )
                    .all()
                )

            rows = saved()
            if wanted - {row.book for row in rows}:
                with _arms_compute_lock:
                    rows = saved()
                    missing = wanted - {row.book for row in rows}
                    if missing:
                        payloads = _all_book_payloads(market)
                        if missing - {item.get("book") for item in payloads}:
                            groups = _scan_us_groups() if market == "us" else _scan_cn_groups()
                            _store_books(market, groups)
                            payloads = _all_book_payloads(market)
                        for fresh in payloads:
                            if fresh.get("book") not in missing:
                                continue
                            row = _save_arms_reading(db, market, day, phase, fresh)
                            rows.append(row)
                            if (
                                market == "us"
                                and phase == "pm"
                                and fresh["book"] == "us_all"
                                and cash_session_closed(now)
                                and us_equity_session_date(now) == day
                            ):
                                remember_breadth(db, fresh)
        if not rows:
            candidates = (
                db.query(ArmsReading)
                .filter(
                    ArmsReading.market == market,
                    ArmsReading.book == _default_book(market),
                    ArmsReading.phase.notin_(_SNAPSHOT_PHASES),
                )
                .order_by(ArmsReading.bar_date.desc())
                .limit(8)
                .all()
            )
            latest = max(
                candidates,
                key=lambda row: (
                    row.bar_date,
                    _closes_session(market, row.phase),
                    _PHASE_RANK.get(row.phase, 0),
                ),
                default=None,
            )
            if latest is not None:
                rows = (
                    db.query(ArmsReading)
                    .filter(
                        ArmsReading.market == market,
                        ArmsReading.bar_date == latest.bar_date,
                        ArmsReading.phase == latest.phase,
                        ArmsReading.book != "legacy",
                    )
                    .all()
                )
        primary = next((row for row in rows if row.book == _default_book(market)), None)
        if primary is None:
            return None, "", []
        # Retry while the percentage is still blank — including older Arms days that
        # only filled some books (e.g. NYSE) before the due day rolled forward.
        pending = bool(due) and any(
            row.above_ma20 is None and row.bar_date == due[0] and row.phase == due[1]
            for row in rows
        )
        stale = _incomplete_ma20_days(market)
        if pending and due:
            _schedule_above_ma20(market, due[0], due[1])
        elif stale:
            _schedule_above_ma20(market, stale[0][0], stale[0][1])
        by_key = {}
        for row in rows:
            item = _public_reading(row)
            if pending and item.get("above_ma20") is None:
                item["ma_pending"] = True
            by_key[item["key"]] = item
        books = []
        for key, _label, _pair in _BOOKS.get(market, ()):
            item = by_key.get(key)
            if not item:
                continue
            narrow_key = _NARROW_OF.get(key)
            if narrow_key and narrow_key in by_key:
                item = {**item, "narrow_key": narrow_key, "narrow": by_key[narrow_key]}
            books.append(item)
        books.sort(key=lambda item: _book_order(market, item.get("key")))
        primary_public = next((item for item in books if item.get("key") == _default_book(market)), books[0])
        return primary_public, _arms_caption(primary.phase), books
    finally:
        db.close()


_close_stop = threading.Event()
_close_thread: threading.Thread | None = None
_CLOSE_MARKETS = ("cn", "us")


def _checkpoint_gaps(market: str, day: date, phase: str) -> tuple[bool, bool]:
    """Whether this close still needs a name list, and whether MA20 is still open."""
    from app.core.database import SessionLocal
    from app.models.entities import ArmsReading

    wanted = {key for key, _label, _pair in _compute_books(market)}
    db = SessionLocal()
    try:
        rows = (
            db.query(ArmsReading.book, ArmsReading.above_ma20)
            .filter(
                ArmsReading.market == market,
                ArmsReading.bar_date == day,
                ArmsReading.phase == phase,
                ArmsReading.book.in_(wanted),
            )
            .all()
        )
    finally:
        db.close()
    found = {row.book for row in rows}
    return bool(wanted - found), any(row.above_ma20 is None for row in rows)


def capture_due_close(market: str) -> None:
    """Store the finished session once. A later pass only fills MA20."""
    due = arms_due(market)
    if not due or market not in _BOOKS:
        return
    day, phase = due
    missing, ma_pending = _checkpoint_gaps(market, day, phase)
    stale = _incomplete_ma20_days(market)
    if not missing and not ma_pending and not stale:
        # Still try to persist tip closes when MA20 already landed via anchors alone.
        _ensure_session_tips(market, day)
        return
    if missing:
        cached = _book_cache.get(market)
        fresh = bool(cached) and time.time() - cached[0] < _LIVE_BREADTH_SECONDS
        if not fresh:
            with _scan_lock:
                if market in _scan_threads:
                    return
                _scan_threads[market] = threading.current_thread()
            try:
                logger.warning("close capture scan %s %s %s", market, day.isoformat(), phase)
                groups = _scan_us_groups() if market == "us" else _scan_cn_groups()
                _store_books(market, groups)
            finally:
                with _scan_lock:
                    _scan_threads.pop(market, None)
    elif ma_pending or stale:
        logger.warning(
            "close capture ma20 %s %s %s stale=%s",
            market,
            day.isoformat(),
            phase,
            ",".join(item[0].isoformat() for item in stale[:5]) or "-",
        )
    ensure_arms_reading(market)
    _ensure_session_tips(market, day)


def _ensure_session_tips(market: str, day: date) -> None:
    """Append the due session's live tips when the bar store is still thin for that day."""
    due = arms_due(market)
    if (
        market not in _LISTS
        or due is None
        or due[0] != day
        or not _closes_session(market, due[1])
        or not _was_session(market, day)
    ):
        return
    from app.core.database import SessionLocal
    from app.services import market_bars

    minimum = _MA_LIST_FLOOR.get(market, 8000)
    db = SessionLocal()
    try:
        if len(market_bars.session_prices(db, market, day)) >= minimum:
            return
        prices = _live_prices(market)
        if not prices:
            return
        written = market_bars.append_session(db, market, day, prices)
        if written:
            logger.warning(
                "close tip catch-up %s %s wrote %s tips (list=%s)",
                market,
                day.isoformat(),
                written,
                len(prices),
            )
    except Exception:
        logger.exception("close tip catch-up failed for %s %s", market, day.isoformat())
        db.rollback()
    finally:
        db.close()


def _close_loop() -> None:
    while not _close_stop.is_set():
        for market in _CLOSE_MARKETS:
            if _close_stop.is_set():
                return
            try:
                capture_due_close(market)
            except Exception:
                logger.exception("close capture failed for %s", market)
        _close_stop.wait(60)


def start_close_capture() -> None:
    """After each cash close, store breadth, Arms, and MA20 without a page visit."""
    global _close_thread
    if _close_thread and _close_thread.is_alive():
        return
    _close_stop.clear()
    _close_thread = threading.Thread(target=_close_loop, daemon=True, name="close-capture")
    _close_thread.start()
    logger.warning("close capture started")


def stop_close_capture() -> None:
    _close_stop.set()


def _book_order(market: str, key: str | None) -> int:
    keys = [item[0] for item in _BOOKS.get(market, ())]
    try:
        return keys.index(key or "")
    except ValueError:
        return len(keys)


_open_counts_cache: dict[str, tuple[float, list[dict]]] = {}


def _open_session_counts(market: str) -> list[dict] | None:
    """Live advance/decline and Arms. None when closed or the live list is still empty.

    An empty live list must not invent a stripped history row: that hid the morning
    Arms checkpoint and told the UI the TRIN was missing.
    """
    if arms_due(market) is not None:
        return None
    now = time.time()
    live = [dict(item) for item in scan_market_books(market)]
    if live:
        _open_counts_cache[market] = (now, live)
        return live
    cached = _open_counts_cache.get(market)
    if cached and now - cached[0] < 30 and cached[1]:
        return cached[1]
    return None


def _attach_arms_reading(payload: dict, market: str) -> None:
    def finish(breadth: dict | None, books: list[dict], extra: str) -> None:
        if market == "us":
            label, tone, note = _read(breadth, payload.get("vix") or {})
        else:
            label, tone, note = _read_ratio(breadth, (breadth or {}).get("universe") or "沪深A股")
        if extra:
            note = f"{note}{extra}"
        if market == "us" and breadth and breadth.get("arms") is not None:
            note = f"{note}按成分自算，不是交易所发布的 TRIN。"
        payload["breadth"] = breadth
        payload["books"] = books
        payload["label"] = label
        payload["tone"] = tone
        payload["note"] = note

    live = _open_session_counts(market)
    if live:
        books = [dict(item) for item in live]
        primary = next((item for item in books if item.get("key") == _default_book(market)), books[0] if books else None)
        finish(primary, books, "这是盘中这一刻，历史图仍用收盘。")
        return
    breadth, caption, books = ensure_arms_reading(market)
    if breadth is None and scan_pending(market):
        extra = "正在分批读取这一套的涨跌家数。"
    else:
        extra = caption if breadth else "还没有收盘结果，阿姆士先空着。"
    finish(breadth, books, extra)


def _read_ratio(breadth: dict | None, name: str) -> tuple[str, str, str]:
    if not breadth or breadth.get("up_ratio") is None:
        return "中性", "info", f"{name}涨跌家数这次没有取到，只看指数。"
    ratio = breadth["up_ratio"]
    universe = breadth.get("universe") or name
    if ratio < 40:
        return "偏弱", "warning", f"{universe}下跌家数更多。"
    if ratio > 60:
        return "偏强", "success", f"{universe}上涨家数更多。"
    return "中性", "info", f"{universe}涨跌接近对半，没有单边。"


_HISTORY_DAYS = 45


def _sina_closes(code: str) -> list[tuple[str, float, float]]:
    try:
        text = _request_text(
            "https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/CN_MarketData.getKLineData",
            params={"symbol": code, "scale": 240, "ma": "no", "datalen": 48},
            referer="https://finance.sina.com.cn/",
            encoding="utf-8",
            timeout=8,
        )
        payload = json.loads(text)
    except Exception:
        return []
    if not isinstance(payload, list):
        return []
    bars: list[tuple[str, float, float]] = []
    for row in payload:
        try:
            bars.append((str(row["day"]), float(row["close"]), float(row["volume"])))
        except (KeyError, TypeError, ValueError):
            continue
    bars.sort()
    return bars


def breadth_history_payload(db, market: str, book: str = "") -> dict:
    from app.models.entities import ArmsReading, BreadthDay

    market = market if market in {"us", "cn", "hk"} else "us"
    book = book or _default_book(market)
    _sync_breadth_days_from_arms(db, market)
    stored = (
        db.query(BreadthDay)
        .filter(BreadthDay.market == market, BreadthDay.book == book)
        .order_by(BreadthDay.bar_date.asc())
        .all()
    )
    checkpoints = (
        db.query(ArmsReading)
        .filter(ArmsReading.market == market, ArmsReading.book == book)
        .order_by(ArmsReading.bar_date.asc(), ArmsReading.phase.asc())
        .all()
    )
    by_day = {}
    for reading in checkpoints:
        prior = by_day.get(reading.bar_date)
        if prior is None or (
            _closes_session(market, reading.phase)
            and (
                not _closes_session(market, prior.phase)
                or _PHASE_RANK.get(reading.phase, 0) >= _PHASE_RANK.get(prior.phase, 0)
            )
        ):
            by_day[reading.bar_date] = reading

    def phase_of(row) -> str:
        reading = by_day.get(row.bar_date)
        return reading.phase if reading and _same_breadth_reading(row, reading) else "pm"
    basis = "成交量" if market == "us" else "成交额"
    label, pair = _book_meta(book)
    universe = label or {"us": "美股", "cn": "沪深A股", "hk": "港股"}[market]
    if pair:
        universe = f"{universe}，对照{pair}"
    notes = {
        "us": "按这一套成分的涨跌家数和成交股数自算，不是交易所发布的 TRIN。高于 MA20 用未复权收盘价，样本太大时这一格先空着。",
        "cn": "按这一套成分的涨跌家数和成交额自算。高于 MA20 用未复权收盘价，样本太大时这一格先空着。",
        "hk": "港股日线这会儿没有返回，历史图先空着。",
    }
    note = notes[market]
    return {
        "book": book,
        "universe": universe,
        "basis": basis,
        "note": note,
        "points": [
            {
                "date": row.bar_date.isoformat(),
                "phase": phase_of(row),
                "advancers": row.advancers,
                "decliners": row.decliners,
                "unchanged": row.unchanged,
                "up_ratio": None if row.up_ratio is None else float(row.up_ratio),
                "breadth": None if row.breadth is None else float(row.breadth),
                "arms": None if row.arms is None else float(row.arms),
                "above_ma20": None if row.above_ma20 is None else float(row.above_ma20),
            }
            for row in stored[-_HISTORY_DAYS:]
        ],
        "signals": _signal_study(db, market, book),
    }


def _signal_study(db, market: str, book: str) -> dict | None:
    from app.services.breadth_signals import signal_study

    try:
        return signal_study(db, market, book)
    except Exception:
        logger.exception("breadth signal study failed for %s %s", market, book)
        return None


def _index_tencent(db, name: str, symbol: str) -> dict:
    from app.services.bars import cn_frozen, hk_frozen, load_bars
    from app.services.market import fetch_tencent_bars
    from app.services.market_scope import market_of

    empty = {"name": name, "last": None, "day_change": None, "ret_5d": None, "history": []}
    kind = market_of(symbol)
    frozen = hk_frozen() if kind == "hk" else cn_frozen()
    try:
        rows = load_bars(db, symbol, lambda: fetch_tencent_bars(symbol, lot_size=1), frozen=frozen)
    except Exception:
        return empty
    return _index_view(name, rows)


def _index_view(name: str, rows: list[dict]) -> dict:
    empty = {"name": name, "last": None, "day_change": None, "ret_5d": None, "ma20": None, "vs_ma20": None, "history": []}
    bars = [(row["d"], row["c"]) for row in rows if row.get("c")]
    if len(bars) < 2:
        return empty
    floor = chart_since().isoformat()
    tail = [(day, price) for day, price in bars if day >= floor]
    if len(tail) < 2:
        return empty
    last = bars[-1][1]
    prev = bars[-2][1]
    base = bars[-6][1] if len(bars) >= 6 else None
    return {
        "name": name,
        "last": round(last, 2),
        "day_change": round((last / prev - 1) * 100, 2) if prev else None,
        "ret_5d": None if not base else round((last / base - 1) * 100, 2),
        **_ma20_fields([price for _, price in bars], last),
        "history": [{"date": day, "close": round(price, 2)} for day, price in tail],
    }
