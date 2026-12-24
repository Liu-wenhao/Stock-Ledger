"""How the paired index moved after each breadth / TRIN condition, over the stored history.

Rule ids and conditions are mirrored by `armsSignalMatches` in HoldingsView.vue.
"""

from __future__ import annotations

import logging
import threading
import time
from statistics import mean

logger = logging.getLogger(__name__)

HORIZONS = (5, 10, 20)

_BOOK_INDEX = {
    "us_all": ("纳斯达克 100", ".ndx"),
    "nyse": ("标普 500", ".inx"),
    "nasdaq": ("纳斯达克 100", ".ndx"),
    "cn_all": ("中证全指", "SSE:000985"),
    "cn_hs300": ("沪深300", "SSE:000300"),
    "cn_star": ("科创50", "SSE:000688"),
    "cn_cyb": ("创业板指", "SZSE:399006"),
}


def _width(x, low=None, high=None):
    ma = x["ma"]
    if ma is None:
        return False
    return (low is None or ma >= low) and (high is None or ma < high)


RULES = (
    ("thrust", "宽度推力", "10 个交易日内宽度曾低于 20%，今天回到 60% 以上",
     lambda x: x["ma"] is not None and x["low10"] is not None and x["low10"] < 20 and x["ma"] >= 60),
    ("washout", "宽度极低", "高于 MA20 占比低于 15%", lambda x: _width(x, None, 15)),
    ("zone_15_30", "宽度 15–30%", "多数成分股在 MA20 下方", lambda x: _width(x, 15, 30)),
    ("zone_30_50", "宽度 30–50%", "不足一半站上 MA20", lambda x: _width(x, 30, 50)),
    ("zone_50_70", "宽度 50–70%", "过半站上 MA20", lambda x: _width(x, 50, 70)),
    ("zone_70_85", "宽度 70–85%", "多数站上 MA20", lambda x: _width(x, 70, 85)),
    ("overheat", "宽度极高", "高于 MA20 占比达到 85% 以上", lambda x: _width(x, 85, None)),
    ("weak_rally", "弱势里的普涨", "A/D ≥ 1.1 且 TRIN < 0.9，但宽度低于 50%",
     lambda x: x["ad"] >= 1.1 and x["trin"] < 0.9 and _width(x, None, 50)),
    ("strong_rally", "强势里的普涨", "A/D ≥ 1.1 且 TRIN < 0.9，宽度 50% 以上",
     lambda x: x["ad"] >= 1.1 and x["trin"] < 0.9 and _width(x, 50, None)),
    ("weak_flush", "弱势里的放量下跌", "A/D ≤ 0.91 且 TRIN > 1.1，宽度低于 50%",
     lambda x: x["ad"] <= 1 / 1.1 and x["trin"] > 1.1 and _width(x, None, 50)),
    ("trin_spike", "单日 TRIN ≥ 2", "跌侧个股的平均成交至少是涨侧的 2 倍", lambda x: x["trin"] >= 2),
    ("trin10_high", "TRIN 10 日均 > 1.2", "连续两周跌侧成交占优", lambda x: x["trin10"] is not None and x["trin10"] > 1.2),
    ("trin10_low", "TRIN 10 日均 < 0.8", "连续两周涨侧成交占优", lambda x: x["trin10"] is not None and x["trin10"] < 0.8),
    ("narrow_lead", "指数强、宽度弱", "指数在自身 MA20 上方，宽度却低于 50%",
     lambda x: x["idx_above"] is True and _width(x, None, 50)),
    ("lagging_index", "宽度强、指数弱", "宽度 50% 以上，指数却在自身 MA20 下方",
     lambda x: x["idx_above"] is False and _width(x, 50, None)),
)

_MIN_DAYS = 15
_MIN_EPISODES = 4
_TTL_SECONDS = 6 * 3600
_cache: dict[tuple[str, str], tuple[float, str, dict]] = {}
_lock = threading.Lock()


def _index_closes(db, market: str, symbol: str) -> dict[str, float]:
    from app.services.bars import load_sina_bars

    if market == "us":
        rows = load_sina_bars(db, symbol)
    else:
        from app.services.market import fetch_tencent_bars

        rows = fetch_tencent_bars(symbol, lot_size=1, limit=1600)
    return {str(row["d"])[:10]: float(row["c"]) for row in rows if row.get("c")}


def _features(rows, closes: dict[str, float]) -> list[dict]:
    days = sorted(closes)
    pos = {day: i for i, day in enumerate(days)}
    data: list[dict] = []
    for row in rows:
        day = row.bar_date.isoformat()
        if day not in pos or row.arms is None or float(row.arms) <= 0 or not row.decliners:
            continue
        i = pos[day]
        item = {
            "d": day,
            "i": i,
            "ad": row.advancers / row.decliners,
            "trin": float(row.arms),
            "ma": None if row.above_ma20 is None else float(row.above_ma20),
            "idx_above": None,
        }
        if i >= 19:
            item["idx_above"] = closes[day] > mean(closes[x] for x in days[i - 19 : i + 1])
        for h in HORIZONS:
            item[h] = (closes[days[i + h]] / closes[day] - 1) * 100 if i + h < len(days) else None
        data.append(item)
    for k, item in enumerate(data):
        window = data[k - 9 : k + 1] if k >= 9 else []
        item["trin10"] = mean(x["trin"] for x in window) if window else None
        prior = [x["ma"] for x in data[k - 10 : k] if x["ma"] is not None] if k >= 10 else []
        item["low10"] = min(prior) if prior else None
    return data


def _summary(sample: list[dict]) -> dict:
    out = {}
    for h in HORIZONS:
        values = [x[h] for x in sample if x[h] is not None]
        out[str(h)] = (
            {"n": len(values), "mean": round(mean(values), 2), "win": round(sum(v > 0 for v in values) / len(values) * 100, 1)}
            if values
            else None
        )
    return out


def _edges(stats: dict, base: dict, horizons=HORIZONS) -> list[tuple[float, float]] | None:
    """(excess mean, excess win rate) against all days, one pair per horizon."""
    out = []
    for h in horizons:
        cell, ref = stats.get(str(h)), base.get(str(h))
        if not cell or not ref:
            return None
        out.append((cell["mean"] - ref["mean"], cell["win"] - ref["win"]))
    return out


def _direction(edges: list[tuple[float, float]]) -> tuple[str, tuple[int, ...]]:
    """Overall lean, else the horizons that lean on their own."""
    excess = mean(e for e, _w in edges)
    wins = mean(w for _e, w in edges)
    if excess >= 0.4 and wins >= 4:
        return "up", HORIZONS
    if excess <= -0.4 and wins <= -4:
        return "down", HORIZONS
    ups = tuple(h for h, (e, w) in zip(HORIZONS, edges) if e >= 0.5 and w >= 8)
    downs = tuple(h for h, (e, w) in zip(HORIZONS, edges) if e <= -0.5 and w <= -8)
    if ups and not downs:
        return "up", ups
    if downs and not ups:
        return "down", downs
    return ("mixed" if ups and downs else "flat"), ()


def _episodes(sample: list[dict]) -> int:
    count, last = 0, None
    for x in sample:
        if last is None or x["i"] - last > 5:
            count += 1
        last = x["i"]
    return count


def _rule_stats(data: list[dict]) -> tuple[dict, list[dict]]:
    base = _summary(data)
    mid = data[len(data) // 2]["d"] if data else ""
    halves = ([x for x in data if x["d"] < mid], [x for x in data if x["d"] >= mid])
    half_base = [_summary(part) for part in halves]
    rules = []
    for rule_id, label, condition, pred in RULES:
        sample = [x for x in data if pred(x)]
        stats = _summary(sample)
        episodes = _episodes(sample)
        edges = _edges(stats, base)
        tone, verdict, lean = "flat", "无明显倾向", ()
        if len(sample) < _MIN_DAYS or episodes < _MIN_EPISODES or edges is None:
            tone, verdict = "thin", "样本不足"
        else:
            tone, lean = _direction(edges)
            word = "偏涨" if tone == "up" else "偏跌"
            if tone == "mixed":
                tone, verdict = "flat", "短长周期方向相反"
            elif tone in {"up", "down"}:
                verdict = f"之后{word}" if lean == HORIZONS else "、".join(f"{h}" for h in lean) + f" 日{word}"
        stable = None
        if lean:
            signs = []
            for part, ref in zip(halves, half_base):
                part_sample = [x for x in part if pred(x)]
                part_edges = _edges(_summary(part_sample), ref, lean) if len(part_sample) >= 5 else None
                signs.append(None if part_edges is None else mean(e for e, _w in part_edges) > 0)
            if None not in signs:
                stable = signs[0] == signs[1] == (tone == "up")
        rules.append(
            {
                "id": rule_id,
                "label": label,
                "condition": condition,
                "days": len(sample),
                "episodes": episodes,
                "stats": stats,
                "tone": tone,
                "verdict": verdict,
                "stable": stable,
            }
        )
    return base, rules


def signal_study(db, market: str, book: str) -> dict | None:
    """Forward index returns after each rule. Cached per book until a new session lands."""
    from app.models.entities import BreadthDay

    pair = _BOOK_INDEX.get(book)
    if not pair:
        return None
    rows = (
        db.query(BreadthDay)
        .filter(BreadthDay.market == market, BreadthDay.book == book)
        .order_by(BreadthDay.bar_date.asc())
        .all()
    )
    if not rows:
        return None
    stamp = rows[-1].bar_date.isoformat()
    key = (market, book)
    with _lock:
        cached = _cache.get(key)
        if cached and cached[1] == stamp and time.time() - cached[0] < _TTL_SECONDS:
            return cached[2]
    name, symbol = pair
    try:
        closes = _index_closes(db, market, symbol)
    except Exception:
        logger.exception("signal study index load failed for %s %s", market, book)
        return cached[2] if cached else None
    data = _features(rows, closes)
    if len(data) < 120:
        return None
    base, rules = _rule_stats(data)
    payload = {
        "index_name": name,
        "start": data[0]["d"],
        "end": data[-1]["d"],
        "days": len(data),
        "horizons": list(HORIZONS),
        "baseline": base,
        "rules": rules,
    }
    with _lock:
        _cache[key] = (time.time(), stamp, payload)
    return payload
