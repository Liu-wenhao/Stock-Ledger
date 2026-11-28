from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
import json
import threading
import zlib

from sqlalchemy.orm import Session

from app.models.entities import IndicatorHistoryCache

_locks: dict[tuple[int, str], threading.Lock] = {}
_lock_guard = threading.Lock()


def _symbol_lock(db: Session, symbol: str) -> threading.Lock:
    key = id(db.get_bind()), symbol
    with _lock_guard:
        return _locks.setdefault(key, threading.Lock())


def _decode(blob: bytes | None) -> dict:
    try:
        payload = json.loads(zlib.decompress(blob).decode("utf-8")) if blob else {}
        return payload if isinstance(payload, dict) else {}
    except (TypeError, zlib.error, UnicodeDecodeError, json.JSONDecodeError):
        return {}


def _signatures(bars: list[dict]) -> list[list[str]]:
    return [
        [str(bar["d"])[:10], sha256(json.dumps(
            [bar.get(field) for field in ("d", "o", "h", "l", "c", "v", "dol")],
            separators=(",", ":"), allow_nan=False,
        ).encode("utf-8")).hexdigest()]
        for bar in bars
    ]


def _save(db: Session, symbol: str, payload: dict) -> None:
    blob = zlib.compress(json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8"))
    dialect = db.get_bind().dialect.name
    if dialect == "sqlite":
        from sqlalchemy.dialects.sqlite import insert

        statement = insert(IndicatorHistoryCache).values(symbol=symbol, payload_blob=blob)
        statement = statement.on_conflict_do_update(index_elements=["symbol"], set_={"payload_blob": blob})
        db.execute(statement)
    elif dialect == "mysql":
        from sqlalchemy.dialects.mysql import insert

        statement = insert(IndicatorHistoryCache).values(symbol=symbol, payload_blob=blob)
        db.execute(statement.on_duplicate_key_update(payload_blob=blob))
    else:
        row = db.get(IndicatorHistoryCache, symbol) or IndicatorHistoryCache(symbol=symbol)
        row.payload_blob = blob
        db.add(row)
    db.commit()


def cached_history_points(
    db: Session, symbol: str, bars: list[dict], page: list[int], since: str,
    *, completed_count: int, source: str, version: int,
) -> list[dict]:
    from app.services.ak_backtest import advice_marks
    from app.services.signals import TARGET_VOL, _history_point, _measure, _sell_strategies

    with _symbol_lock(db, symbol):
        row = db.get(IndicatorHistoryCache, symbol)
        payload = _decode(row.payload_blob if row else None)
        header = [1, source, version, TARGET_VOL, since]
        if payload.get("header") != header:
            payload = {"header": header, "signatures": [], "points": {}, "advice": {}}
        old_signatures = payload.get("signatures", [])
        signatures = _signatures(bars[:completed_count])
        common = 0
        for previous, current in zip(old_signatures, signatures):
            if previous != current:
                break
            common += 1
        dirty = row is None or old_signatures != signatures
        if common < len(old_signatures):
            valid_days = {signature[0] for signature in signatures[:common]}
            payload["points"] = {day: point for day, point in payload["points"].items() if day in valid_days}
        payload["signatures"] = signatures
        advice = advice_marks(symbol, bars[:completed_count], since, cache=payload["advice"])
        if len(bars) > completed_count:
            advice = advice_marks(symbol, bars, since, cache=deepcopy(payload["advice"]))
        points = []
        for index in page:
            day = str(bars[index]["d"])[:10]
            point = deepcopy(payload["points"].get(day)) if index < completed_count else None
            if point is None:
                stats = _measure(bars[max(0, index - 299):index + 1], None, symbol, with_conditions=True)
                if not stats:
                    continue
                point = _history_point(stats)
                sells = _sell_strategies(bars[max(0, index - 139):index + 1]) if index >= 24 else []
                previous_sells = _sell_strategies(bars[max(0, index - 140):index]) if index >= 25 else []
                previous_ready = {pack["id"] for pack in previous_sells if pack["ready"]}
                fresh = [pack["name"] for pack in sells if pack["ready"] and pack["id"] not in previous_ready]
                point["sells"] = sells
                point["advice"] = [{"side": "S", "kind": "rule", "rule": "、".join(fresh), "reason": "卖出规则成立"}] if fresh else []
                if index < completed_count:
                    payload["points"][day] = deepcopy(point)
                    dirty = True
            point["advice"] = [*advice.get(day, []), *point.get("advice", [])]
            points.append(point)
        if dirty:
            _save(db, symbol, payload)
        return points
