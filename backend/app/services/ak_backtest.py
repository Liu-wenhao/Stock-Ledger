"""Evaluate fixed buy rules with explicit execution and data assumptions, without trading."""

from __future__ import annotations

import bisect
import logging
import math
import time
from collections import defaultdict
from copy import deepcopy
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

import pandas as pd
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models.entities import BreadthDay, SymbolMeta
from app.services.backtest_quality import (
    HISTORY_DEPTH,
    MARKET_CURRENCIES,
    MARKET_TIMEZONES,
    WARMUP_BARS,
    BacktestOptions,
    BacktestSnapshot,
    coverage_row,
    data_fingerprint,
    normalize_bars,
    session_days,
)
from app.services.market_bars import data_version
from app.services.market_scope import market_of
from app.services.position_scope import position_symbols
from app.services.price_history import load_history_bars, uses_market_store
from app.services.signals import (
    ALPHA_RULE_CATALOG,
    _alpha_strategies,
    _measure,
    _rsi,
    _sell_strategies,
    _stop_candle,
    is_etf,
    wilder_atr,
)

logger = logging.getLogger(__name__)
logging.getLogger("akquant").setLevel(logging.WARNING)

_CACHE_SECONDS = 600
_cache: dict[str, tuple[float, dict]] = {}
# Whole book. Core names share 50% of it, satellite names share 30%, the rest stays in cash.
CASH = 30_000.0
# The A-share book is in yuan and trades in lots of 100, so it needs a larger total.
_MARKET_CASH = {"cn": 300_000.0}
_EVEN_SHARE = 0.8

# After any full exit, wait five sessions before the next buy on that name.
_LOSS_COOLDOWN = 5
_TREND_RULES = {"ma_crossover_v1", "volatility_compression_breakout_v1"}
# A reversal buy may lose at most this share of the whole book if its ATR stop is hit.
_REVERSAL_RISK = 0.01

RULE_NAME = {
    "ma_crossover_v1": "均线交叉",
    "rsi_reversion_v1": "RSI超卖",
    "volatility_compression_breakout_v1": "收缩突破",
    "mean_reversion_oversold_v1": "超跌反弹",
}

# 同日共振时谁说了算：趋势在前，防止被反转规则的「触及 MA20」提前清仓。
_PRIORITY = (
    "volatility_compression_breakout_v1",
    "ma_crossover_v1",
    "rsi_reversion_v1",
    "mean_reversion_oversold_v1",
)
# US fills move against the order by this share of the price. The A-share broker
# profile already carries its own slippage.
_US_SLIPPAGE = 0.0002
# A-share commission on both sides, with no minimum per order.
_CN_COMMISSION = 0.0001
# A-share stamp duty, charged on sells only.
_CN_STAMP_TAX = 0.0005
# The index the US book is compared with. Its local daily bars have no gaps.
_US_INDEX = "SPY"


def _stop_multiple(rule: str) -> float:
    """ATR stop multiple. ALPHA_RULE_CATALOG is the only place this number is written."""
    for item in ALPHA_RULE_CATALOG:
        if item["id"] == rule:
            return float(item["stop_atr"])
    return 2.0


def _fresh_sells(rows: list[dict], before: set[str] | None) -> tuple[list[str], set[str]]:
    """Names of the sell rules that turned ready on the last bar, and the ids ready now.
    `before` holds the ids ready on the previous bar; None means work it out from the bars."""
    if before is None:
        before = {pack["id"] for pack in _sell_strategies(rows[:-1]) if pack["ready"]} if len(rows) > 25 else set()
    ready = [pack for pack in _sell_strategies(rows) if pack["ready"]]
    return [pack["name"] for pack in ready if pack["id"] not in before], {pack["id"] for pack in ready}


def _spendable(cash: float) -> float:
    """Cash left for shares after setting aside fees: 0.2% of the cash, at least 5."""
    return max(0.0, cash - max(cash * 0.002, 5.0))


def _series(history, current: float) -> list[float]:
    return [float(item) for item in history]


def _build_strategy_class():
    from akquant import Strategy
    from akquant.backtest.fill_mode import CurrentClose, NextOpen

    class BookStrategy(Strategy):
        # 反转规则算单笔风险用的总本金；没给时退回这只自己的现金。
        risk_base = 0.0
        signal_execution = "current_close"

        def __init__(self):
            super().__init__()
            self.pending: dict[str, str] = {}
            self.opening: dict[str, dict] = {}
            self.state: dict[str, dict] = {}
            self.cooldown: dict[str, int] = {}
            self.cooldown_start: dict[str, int] = {}
            self.ticks: dict[str, int] = {}
            self.fill_log: list[dict] = []

        def _fill_mode(self):
            return CurrentClose() if self.signal_execution == "current_close" else NextOpen()

        def on_order(self, order):
            status = str(order.status).rsplit(".", 1)[-1].lower()
            if status not in {"rejected", "cancelled", "canceled", "expired"}:
                return
            state = self.state.get(order.symbol)
            if state is None:
                return
            side = str(order.side).rsplit(".", 1)[-1].lower()
            if side == "sell":
                state["closing"] = False
                before = state.pop("trim_before", None)
                if before is not None and not float(order.filled_quantity or 0):
                    state["sold_15"], state["sold_25"] = before
            elif float(state.get("add_qty") or 0) and not float(order.filled_quantity or 0):
                state["batches"] = max(1, int(state["batches"]) - 1)
                state["add_qty"] = 0

        def on_trade(self, trade):
            symbol = trade.symbol
            side = str(trade.side).rsplit(".", 1)[-1].lower()
            quantity = float(trade.quantity)
            price = float(trade.price)
            order = self.get_order(trade.order_id)
            self.fill_log.append({
                "timestamp": trade.timestamp,
                "signal_timestamp": getattr(order, "created_at", trade.timestamp),
                "side": side,
                "quantity": quantity,
                "price": price,
                "commission": float(trade.commission),
                "tag": str(getattr(order, "tag", "") or ""),
            })
            state = self.state.get(symbol)
            if side == "buy":
                if state is None:
                    opened = self.opening.pop(symbol, {})
                    rules = opened.get("rules") or self.pending.pop(symbol, "")
                    state = {
                        "rules": rules,
                        "init_entry": price,
                        "entry": price,
                        "last_buy_price": price,
                        "high": price,
                        "atr0": float(opened.get("atr0") or 0),
                        "held_days": 0,
                        "trend": bool(opened.get("trend")),
                        "slice": int(opened.get("slice") or 0),
                        "batches": int(opened.get("batches") or 1),
                        "last_add_day": 0,
                        "shares": quantity,
                        "add_qty": 0.0,
                        "sold_15": False,
                        "sold_25": False,
                        "closing": False,
                    }
                    self.state[symbol] = state
                else:
                    previous = float(state["shares"])
                    state["entry"] = (float(state["entry"]) * previous + price * quantity) / (previous + quantity)
                    state["shares"] = previous + quantity
                    state["last_buy_price"] = price
                    state["add_qty"] = max(0.0, float(state.get("add_qty") or 0) - quantity)
            elif state is not None:
                state["shares"] = max(0.0, float(state["shares"]) - quantity)
                if state["shares"] <= 1e-6:
                    self.state.pop(symbol, None)
                    self.pending.pop(symbol, None)
                    self.opening.pop(symbol, None)
                    self.cooldown[symbol] = _LOSS_COOLDOWN
                    self.cooldown_start[symbol] = trade.timestamp

        def _bars(self, bar):
            symbol = bar.symbol
            closes = _series(self.get_history(HISTORY_DEPTH, symbol, "close"), bar.close)
            opens = _series(self.get_history(HISTORY_DEPTH, symbol, "open"), bar.open)
            highs = _series(self.get_history(HISTORY_DEPTH, symbol, "high"), bar.high)
            lows = _series(self.get_history(HISTORY_DEPTH, symbol, "low"), bar.low)
            volumes = _series(self.get_history(HISTORY_DEPTH, symbol, "volume"), bar.volume)
            size = min(len(closes), len(opens), len(highs), len(lows), len(volumes))
            rows = []
            for i in range(size):
                opened = opens[-size + i]
                high = highs[-size + i]
                low = lows[-size + i]
                close = closes[-size + i]
                volume = volumes[-size + i]
                if not all(math.isfinite(value) for value in (opened, high, low, close, volume)):
                    continue
                rows.append({"o": opened, "h": high, "l": low, "c": close, "v": volume})
            return rows, [row["c"] for row in rows]

        def _primary(self, rules: list[str]) -> str:
            for rule in _PRIORITY:
                if rule in rules:
                    return rule
            return rules[0] if rules else "ma_crossover_v1"

        def _risk(self, rule: str, atr0: float) -> float:
            # 1R = 初始 ATR 止损距离（目录里的止损倍数 × 买入当日 ATR）
            return _stop_multiple(rule) * atr0

        def _broken(self, rule: str, init_entry: float, close: float, held: int, ma20: float, atr0: float, atr_t: float) -> str:
            # 初始 ATR 止损锚定首笔入场价 init_entry，防止盈利加仓摊高均价后被正常回踩误杀
            multiple = _stop_multiple(rule)
            if close <= init_entry - multiple * atr0:
                return f"跌破{multiple:.1f}倍ATR止损"
            if rule == "ma_crossover_v1" and held >= 3 and close < ma20 - 0.3 * atr_t:
                return "跌破MA20下方0.3倍ATR"
            if rule == "volatility_compression_breakout_v1" and close < ma20 - 0.3 * atr_t:
                return "跌破MA20下方0.3倍ATR"
            return ""

        def _time_stop(self, rule: str, init_entry: float, close: float, held: int, atr0: float) -> str:
            # 四条策略专属时间证伪止损（趋势策略浮盈达 1.5*ATR 自动豁免）
            gain_atr = (close - init_entry) / atr0 if atr0 > 0 else 0.0
            if rule == "ma_crossover_v1" and held >= 15 and gain_atr < 1.5:
                return "满15日浮盈未达1.5倍ATR"
            if rule == "volatility_compression_breakout_v1" and held >= 20 and gain_atr < 1.5:
                return "满20日浮盈未达1.5倍ATR"
            if rule == "rsi_reversion_v1" and held >= 10:
                return "持有满10日离场"
            if rule == "mean_reversion_oversold_v1" and held >= 8:
                return "持有满8日离场"
            return ""

        def _trail(self, rule: str, init_entry: float, close: float, high: float, ma20: float, peak: float, atr0: float, atr_t: float) -> str:
            spanned = (peak - init_entry) / atr0 if atr0 > 0 else 0.0
            if rule == "ma_crossover_v1":
                if spanned >= 2.5 and close <= peak - 2.2 * atr_t:
                    return "ATR吊灯止盈(回落2.2倍ATR)"
            elif rule == "rsi_reversion_v1":
                if close >= init_entry + 3.0 * atr0:
                    return "达到3倍ATR目标止盈"
                if high >= ma20:
                    return "最高价触及MA20止盈"
            elif rule == "volatility_compression_breakout_v1":
                if spanned >= 2.0 and close <= peak - 2.0 * atr_t:
                    return "VCP吊灯止盈(回落2倍ATR)"
            elif rule == "mean_reversion_oversold_v1":
                if high >= ma20:
                    return "最高价触及MA20止盈"
                if spanned >= 1.5 and close <= peak - 1.2 * atr_t:
                    return "超跌反弹回落1.2倍ATR止盈"
            return ""

        def _book_flat(self, symbol: str, tag: str = "清仓") -> None:
            # close_position() drops the tag in this akquant build; sell() keeps it,
            # so the exit reason survives into trades_df.exit_tag and the chart.
            held = float(self.get_position(symbol) or 0)
            if held > 0:
                self.cancel_all_orders(symbol)
                state = self.state.get(symbol)
                if state is not None:
                    state["closing"] = True
                self.sell(symbol=symbol, quantity=int(held), tag=tag, fill_mode=self._fill_mode())
            else:
                self.close_position(symbol)

        def _trim(self, symbol: str, held: float, keep_fraction: float, tag: str = "分批止盈", second_target: bool = False) -> None:
            lot = 100 if market_of(symbol) == "cn" else 1
            qty = int(held)
            keep = max(lot, int(qty * keep_fraction / lot) * lot)
            if keep >= qty:
                return
            state = self.state.get(symbol)
            if state is not None:
                state["trim_before"] = (state["sold_15"], state["sold_25"])
                state["sold_15"] = True
                state["sold_25"] = state["sold_25"] or second_target
            self.sell(symbol=symbol, quantity=qty - keep, tag=tag, fill_mode=self._fill_mode())

        def on_bar(self, bar):
            symbol = bar.symbol
            tick = self.ticks.get(symbol, 0) + 1
            self.ticks[symbol] = tick
            held = float(self.get_position(symbol) or 0)
            rows, closes = self._bars(bar)
            if not math.isfinite(float(bar.volume)) or float(bar.volume) <= 0:
                return
            if held > 0:
                state = self.state.get(symbol)
                if state is None:
                    atrs = wilder_atr(rows)
                    opened = self.opening.pop(symbol, {})
                    self.pending.pop(symbol, None)
                    first_px = float(opened.get("price") or bar.open or bar.close)
                    state = {
                        "rules": opened.get("rules") or self.pending.get(symbol, ""),
                        "init_entry": first_px,
                        "entry": first_px,
                        "last_buy_price": first_px,
                        "high": max(first_px, float(bar.high)),
                        "atr0": float(opened.get("atr0") or 0) or (atrs[-1] if atrs else 0.0),
                        "held_days": max(0, tick - int(opened.get("tick") or tick)),
                        "trend": bool(opened.get("trend")),
                        "slice": int(opened.get("slice") or 0),
                        "batches": int(opened.get("batches") or 1),
                        "last_add_day": 0,
                        "shares": float(held),
                        "add_fill_price": 0.0,
                        "sold_15": False,
                        "sold_25": False,
                        "closing": False,
                    }
                    self.state[symbol] = state
                else:
                    state["held_days"] = int(state.get("held_days") or 0) + 1
                if state["closing"]:
                    return

                # 每根持仓 K 线都记下卖出规则的状态，「刚成立」才能和前一天比。
                fresh_sells, state["sell_ready"] = _fresh_sells(rows, state.get("sell_ready"))
                state["high"] = max(state["high"], float(bar.high))
                rules = [part for part in str(state.get("rules") or "").split(",") if part]
                primary = self._primary(rules)
                init_entry = float(state.get("init_entry") or state["entry"])
                entry = float(state["entry"])
                atr0 = float(state.get("atr0") or 0)
                close = float(bar.close)
                high = float(bar.high)
                ma20 = sum(closes[-20:]) / 20 if len(closes) >= 20 else close
                atr_t = wilder_atr(rows)[-1] if rows else 0.0
                held_days = int(state["held_days"])

                # 1. 破位止损 / 策略专属时间止损 / 40天全局失效清仓
                broken_reason = self._broken(primary, init_entry, close, held_days, ma20, atr0, atr_t) if atr0 > 0 else ""
                time_reason = self._time_stop(primary, init_entry, close, held_days, atr0) if atr0 > 0 else ""
                stale_reason = ""
                if held_days >= 40 and len(rows) >= 25:
                    packs = _alpha_strategies(rows, _rsi(closes), _stop_candle(rows), is_etf(symbol))
                    if not any(pack.get("ready") for pack in packs):
                        stale_reason = "满40日且四条规则均不成立"

                exit_tag = broken_reason or time_reason or stale_reason
                if exit_tag:
                    self._book_flat(symbol, tag=exit_tag)
                    return

                # 2. 吊灯移动止盈 & 反转触及MA20止盈（解除原 runner 死锁，全天候生效）
                trail_reason = self._trail(primary, init_entry, close, high, ma20, state["high"], atr0, atr_t) if atr0 > 0 else ""
                if trail_reason:
                    self._book_flat(symbol, tag=trail_reason)
                    return

                # 2b. 卖出规则：四条卖出规则任一条当天刚成立（前一天还不成立），整笔清仓
                if fresh_sells:
                    self._book_flat(symbol, tag="卖出规则：" + "、".join(fresh_sells))
                    return

                if self.get_open_orders(symbol):
                    return

                # 3. 趋势策略专属：+1.5R 与 +2.5R 分批减仓，尾仓交给上面的 ATR 吊灯
                risk = self._risk(primary, atr0) if atr0 > 0 else 0.0
                qty = int(held)
                lot = 100 if market_of(symbol) == "cn" else 1
                if state["trend"] and risk > 0:
                    gain = close - init_entry
                    if qty >= lot * 3:
                        if gain >= 2.5 * risk and not state["sold_25"]:
                            self._trim(symbol, held, 1 / 3 if not state["sold_15"] else 0.5, tag="+2.5R减仓1/3", second_target=True)
                            return
                        if gain >= 1.5 * risk and not state["sold_15"]:
                            self._trim(symbol, held, 2 / 3, tag="+1.5R减仓1/3")
                            return

                if state["trend"] and int(state["batches"]) < 3 and not state["sold_15"] and not self.get_open_orders():
                    last_add_day = int(state.get("last_add_day") or 0)
                    min_step = float(state.get("last_buy_price") or entry) + 0.25 * atr0
                    if close > entry and close >= min_step and held_days > last_add_day:
                        affordable = int(_spendable(float(self.cash)) / close / lot) * lot if close > 0 else 0
                        add = min(int(state["slice"]), affordable)
                        if add >= lot:
                            label = RULE_NAME.get(primary, "趋势加仓")
                            state["add_qty"] = add
                            state["add_fill_price"] = close
                            state["batches"] = int(state["batches"]) + 1
                            state["last_add_day"] = held_days
                            self.buy(symbol=symbol, quantity=add, tag=label, fill_mode=self._fill_mode())
                return

            # ==================== 空仓扫描与首笔建仓 ====================
            # 上一根的买单没有变成持仓，清掉没成交的规则，避免后面误用。
            self.state.pop(symbol, None)
            if self.get_open_orders():
                return
            self.pending.pop(symbol, None)
            self.opening.pop(symbol, None)
            waiting = self.cooldown.get(symbol, 0)
            if waiting:
                if bar.timestamp != self.cooldown_start.get(symbol):
                    self.cooldown[symbol] = waiting - 1
                return
            if len(rows) < WARMUP_BARS:
                return
            packs = _alpha_strategies(rows, _rsi(closes), _stop_candle(rows), is_etf(symbol))
            ready = [pack for pack in packs if pack.get("ready")]
            if not ready:
                return
            price = float(bar.close)
            lot = 100 if market_of(symbol) == "cn" else 1
            if price <= 0:
                return
            # 这份本金全部可用，只留出手续费
            plan = int(_spendable(float(self.cash)) / price / lot) * lot
            if plan < lot:
                return
            ids = [pack["id"] for pack in ready]
            primary = self._primary(ids)
            trend = primary in _TREND_RULES
            atrs = wilder_atr(rows)
            atr0 = atrs[-1] if atrs else 0.0
            quantity = plan
            slice_qty = plan
            if trend:
                slice_qty = int(plan / 3 / lot) * lot
                quantity = slice_qty if slice_qty >= lot else plan
                trend = quantity < plan
            else:
                # 反转规则一次买入：打到 ATR 止损时的亏损不超过总本金的 1%。
                stop_distance = _stop_multiple(primary) * atr0
                if stop_distance > 0:
                    base = float(self.risk_base or 0) or float(self.cash)
                    capped = int(base * _REVERSAL_RISK / stop_distance / lot) * lot
                    quantity = min(plan, capped)
                    if quantity < lot:
                        return  # 连一手都超过风险上限，这次不买
            names = "、".join(pack["name"] for pack in ready)
            self.opening[symbol] = {
                "rules": ",".join(ids),
                "trend": trend,
                "slice": quantity if trend else plan,
                "batches": 1,
                "price": price,
                "atr0": atr0,
                "tick": tick,
            }
            self.pending[symbol] = ",".join(ids)
            self.buy(symbol=symbol, quantity=quantity, tag=names, fill_mode=self._fill_mode())

    return BookStrategy

_Strategy = _build_strategy_class()


def _build_hold_class():
    from akquant import Strategy
    from akquant.backtest.fill_mode import CurrentClose, NextOpen

    class HoldStrategy(Strategy):
        signal_execution = "current_close"

        def __init__(self):
            super().__init__()
            self.submitted = False

        def on_order(self, order):
            status = str(order.status).rsplit(".", 1)[-1].lower()
            if status in {"rejected", "cancelled", "canceled", "expired"} and not float(order.filled_quantity or 0):
                self.submitted = False

        def on_bar(self, bar):
            if self.submitted or float(bar.volume) <= 0:
                return
            history = self.get_history(HISTORY_DEPTH, bar.symbol, "close")
            if sum(math.isfinite(float(value)) for value in history) < WARMUP_BARS:
                return
            lot = 100 if market_of(bar.symbol) == "cn" else 1
            quantity = int(_spendable(float(self.cash)) / float(bar.close) / lot) * lot
            self.submitted = True
            if quantity >= lot:
                mode = CurrentClose() if self.signal_execution == "current_close" else NextOpen()
                self.buy(symbol=bar.symbol, quantity=quantity, tag="买入不动", fill_mode=mode)

    return HoldStrategy


_HoldStrategy = _build_hold_class()

_advice_cache: dict[tuple, dict] = {}


def advice_marks(
    symbol: str, bars: list[dict], since: str, *, cache: dict | None = None,
) -> dict[str, list[dict]]:
    """Suggested buys and sells by day for the trend chart.

    One position without share counts is walked from the first day on or after `since`:
    buy at the close of a day a rule is ready, then leave on the engine's own stop, time
    and take-profit checks, and wait out the cooldown. The walk always starts on the same
    day, so paging the chart to older bars never moves a mark.
    """
    rows = []
    for bar in bars:
        close = bar.get("c")
        if not close:
            continue
        close = float(close)
        rows.append(
            {
                "d": str(bar["d"])[:10],
                "o": float(bar.get("o") or close),
                "h": float(bar.get("h") or close),
                "l": float(bar.get("l") or close),
                "c": close,
                "v": float(bar.get("v") or 0),
            }
        )
    if not rows:
        return {}
    key = (symbol, since)
    persistent = cache is not None
    cache = cache if persistent else _advice_cache.get(key, {})
    old_rows = cache.get("rows", []) if cache.get("version") == 1 and cache.get("key") == list(key) else []
    if old_rows == rows:
        return deepcopy(cache.get("marks", {}))
    start = 0
    state = {"held": None, "waiting": 0}
    saved_marks = {}
    if old_rows and rows[:len(old_rows)] == old_rows:
        start = len(old_rows)
        state = deepcopy(cache["state"])
        saved_marks = cache.get("marks", {})
    elif old_rows and len(old_rows) == len(rows) and rows[:-1] == old_rows[:-1]:
        start = len(rows) - 1
        state = deepcopy(cache["before_last"])
        saved_marks = {day: marks for day, marks in cache.get("marks", {}).items() if day < rows[-1]["d"]}
    etf = is_etf(symbol)
    marks: dict[str, list[dict]] = defaultdict(list, deepcopy(saved_marks))
    held: dict | None = state["held"]
    waiting = state["waiting"]
    before_last = deepcopy(state)
    for index in range(start, len(rows)):
        row = rows[index]
        before_last = {"held": deepcopy(held), "waiting": waiting}
        if row["d"] < since or index + 1 < 25:
            continue
        window = rows[max(0, index - 139) : index + 1]
        closes = [item["c"] for item in window]
        close = row["c"]
        atrs = wilder_atr(window)
        atr_t = atrs[-1] if atrs else 0.0
        if held:
            held["days"] += 1
            previous_ready = held.get("sell_ready")
            fresh_sells, ready_sells = _fresh_sells(window, set(previous_ready) if previous_ready is not None else None)
            held["sell_ready"] = sorted(ready_sells)
            held["high"] = max(held["high"], row["h"])
            rule, entry, atr0, days = held["rule"], held["entry"], held["atr0"], held["days"]
            ma20 = sum(closes[-20:]) / 20 if len(closes) >= 20 else close
            reason = ""
            if atr0 > 0:
                reason = _Strategy._broken(None, rule, entry, close, days, ma20, atr0, atr_t) or _Strategy._time_stop(
                    None, rule, entry, close, days, atr0
                )
            if not reason and days >= 40:
                packs = _alpha_strategies(window, _rsi(closes), _stop_candle(window), etf)
                if not any(pack.get("ready") for pack in packs):
                    reason = "满40日且四条规则均不成立"
            if not reason and atr0 > 0:
                reason = _Strategy._trail(None, rule, entry, close, row["h"], ma20, held["high"], atr0, atr_t)
            if not reason and fresh_sells:
                reason = "卖出规则：" + "、".join(fresh_sells)
            if reason:
                marks[row["d"]].append({"side": "S", "rule": RULE_NAME.get(rule, ""), "reason": reason})
                held = None
                waiting = _LOSS_COOLDOWN
                continue
            # Same partial exits as the engine's trend rules; the rest stays on.
            risk = _stop_multiple(rule) * atr0
            if rule in _TREND_RULES and risk > 0:
                gain = close - entry
                trimmed = ""
                if gain >= 2.5 * risk and not held["sold_25"]:
                    trimmed = "+2.5R减仓1/3"
                    held["sold_15"] = held["sold_25"] = True
                elif gain >= 1.5 * risk and not held["sold_15"]:
                    trimmed = "+1.5R减仓1/3"
                    held["sold_15"] = True
                if trimmed:
                    marks[row["d"]].append({"side": "S", "rule": RULE_NAME.get(rule, ""), "reason": trimmed})
            continue
        if waiting:
            waiting -= 1
            continue
        packs = _alpha_strategies(window, _rsi(closes), _stop_candle(window), etf)
        ready = [pack for pack in packs if pack.get("ready")]
        if not ready:
            continue
        ids = [pack["id"] for pack in ready]
        rule = next((item for item in _PRIORITY if item in ids), ids[0])
        held = {
            "rule": rule,
            "entry": close,
            "atr0": atr_t,
            "days": 0,
            "high": close,
            "sold_15": False,
            "sold_25": False,
        }
        marks[row["d"]].append(
            {"side": "B", "rule": RULE_NAME.get(rule, ""), "reason": "、".join(pack["name"] for pack in ready)}
        )
    cache.clear()
    cache.update({
        "version": 1,
        "key": list(key),
        "rows": rows,
        "marks": dict(marks),
        "state": {"held": held, "waiting": waiting},
        "before_last": before_last,
    })
    if not persistent:
        if len(_advice_cache) > 64:
            _advice_cache.clear()
        _advice_cache[key] = cache
    return deepcopy(dict(marks))


def _symbols(db: Session, market: str) -> list[str]:
    return position_symbols(db, get_settings().default_portfolio_id, market)


def list_backtest_symbols(db: Session, market: str) -> list[dict]:
    """Held and closed symbols eligible for backtest/validation in this market."""
    portfolio_id = get_settings().default_portfolio_id
    held = set(position_symbols(db, portfolio_id, market, include_closed=False))
    all_symbols = position_symbols(db, portfolio_id, market, include_closed=True)
    names = {
        row.symbol: row.name or ""
        for row in db.query(SymbolMeta).filter(SymbolMeta.symbol.in_(all_symbols)).all()
    } if all_symbols else {}
    ordered = sorted(all_symbols, key=lambda symbol: (0 if symbol in held else 1, symbol))
    return [
        {"symbol": symbol, "name": names.get(symbol, ""), "held": symbol in held}
        for symbol in ordered
    ]


def _resolve_symbols(
    db: Session, market: str, symbols: list[str] | tuple[str, ...] | None = None,
) -> tuple[str, ...]:
    allowed = _symbols(db, market)
    if symbols is None:
        return tuple(allowed)
    cleaned = list(dict.fromkeys(str(item).strip().upper() for item in symbols if str(item).strip()))
    if not cleaned:
        raise ValueError("请至少选择一只回测标的")
    allowed_set = set(allowed)
    unknown = [item for item in cleaned if item not in allowed_set]
    if unknown:
        raise ValueError("所选标的须在当前市场的持仓或已清仓范围内")
    return tuple(sorted(cleaned))


def _frame(symbol: str, bars: list[dict]) -> pd.DataFrame:
    bars, invalid, warnings = normalize_bars(bars)
    if invalid:
        raise ValueError("；".join(warnings))
    rows = []
    for bar in bars:
        rows.append(
            {
                "date": bar["d"],
                "open": bar["o"],
                "high": bar["h"],
                "low": bar["l"],
                "close": bar["c"],
                "volume": bar["v"],
                "symbol": symbol,
            }
        )
    return pd.DataFrame(rows)


def _in_window(frame: pd.DataFrame, start: date | None, end: date | None) -> pd.DataFrame:
    if start is None and end is None:
        return frame
    dates = frame["date"].astype(str).str.slice(0, 10)
    mask = pd.Series(True, index=frame.index)
    if start is not None:
        mask &= dates >= start.isoformat()
    if end is not None:
        mask &= dates <= end.isoformat()
    return frame.loc[mask]


def _uses_market_store(symbol: str) -> bool:
    return uses_market_store(symbol)


def _backtest_bars(db: Session, symbol: str, *, end: date | None = None) -> list[dict]:
    return load_history_bars(db, symbol, end=end, fetch_missing=False)


def backtest_candles(
    db: Session,
    symbol: str,
    start: date | None = None,
    end: date | None = None,
    pad_before: int = 40,
    pad_after: int = 10,
) -> dict:
    """Daily bars around one backtest cycle, padded so the B/S marks have context."""
    key = str(symbol or "").strip().upper()
    meta = db.query(SymbolMeta).filter(SymbolMeta.symbol == key).first()
    payload = {"symbol": key, "name": meta.name if meta else None, "candles": []}
    rows, invalid, warnings = normalize_bars(_backtest_bars(db, key))
    if invalid:
        raise ValueError("；".join(warnings))
    dates = [str(bar["d"])[:10] for bar in rows]
    lo = bisect.bisect_left(dates, start.isoformat()) if start else 0
    hi = bisect.bisect_right(dates, end.isoformat()) if end else len(rows)
    if lo >= hi:
        return payload
    lo = max(0, lo - pad_before)
    hi = min(len(rows), hi + pad_after)
    candles = []
    for i in range(lo, hi):
        # Evaluate every rule on the history ending at this bar, so any date — not just
        # signal days — can show which hard/optional checks passed. Labels live in the
        # rule catalog; only the booleans travel, keeping the payload small.
        window = rows[max(0, i - 139) : i + 1]
        checks: list[dict] = []
        sells: list[dict] = []
        if len(window) >= 25:
            closes = [bar["c"] for bar in window]
            packs = _alpha_strategies(
                window, _rsi(closes), _stop_candle(window), is_etf(key), with_conditions=True
            )
            checks = [
                {
                    "ready": bool(pack.get("ready")),
                    "core": [bool(item["ok"]) for item in pack.get("core", [])],
                    "opt": [bool(item["ok"]) for item in pack.get("optional", [])],
                }
                for pack in packs
            ]
            # Sell rules with at least one core hit, labels included.
            sells = [
                {key: pack[key] for key in ("name", "ready", "need", "opt_hits", "core", "optional")}
                for pack in _sell_strategies(window)
                if any(item["ok"] for item in pack["core"])
            ]
        candles.append(
            {
                "d": dates[i],
                "o": rows[i]["o"],
                "h": rows[i]["h"],
                "l": rows[i]["l"],
                "c": float(rows[i]["c"]),
                "v": float(rows[i].get("v") or 0),
                "checks": checks,
                "sells": sells,
            }
        )
    payload["candles"] = candles
    return payload


def engine_source() -> str:
    """The core engine as it actually runs: rule catalog, buy checks, and the book strategy."""
    import ast
    import inspect
    import textwrap

    from app.services import signals
    from app.services.signals import _alpha_strategies as alpha_checks

    module_src = inspect.getsource(signals)
    catalog_src = ""
    for node in ast.parse(module_src).body:
        targets = node.targets if isinstance(node, ast.Assign) else [getattr(node, "target", None)]
        if any(getattr(target, "id", "") == "ALPHA_RULE_CATALOG" for target in targets):
            catalog_src = ast.get_source_segment(module_src, node) or ""
            break

    trend = ", ".join(f'"{name}"' for name in sorted(_TREND_RULES))
    header = (
        "import math\n"
        "from statistics import mean\n"
        "from app.services.market_scope import market_of\n"
        "from app.services.signals import (\n"
        "    _bandwidths, _bearish_pattern, _bullish_pattern, _percentile,\n"
        "    _rsi, _stop_candle, is_etf, wilder_atr,\n"
        ")\n"
        "\n"
        f"HISTORY_DEPTH = {HISTORY_DEPTH}\n"
        f"WARMUP_BARS = {WARMUP_BARS}\n"
        f"RULE_NAME = {RULE_NAME!r}\n"
        f"_LOSS_COOLDOWN = {_LOSS_COOLDOWN}\n"
        f"_TREND_RULES = {{{trend}}}\n"
        f"_REVERSAL_RISK = {_REVERSAL_RISK}\n"
        f"_US_SLIPPAGE = {_US_SLIPPAGE}\n"
        "_PRIORITY = (\n" + "".join(f'    "{name}",\n' for name in _PRIORITY) + ")\n"
        "\n"
        + inspect.getsource(_stop_multiple)
        + "\n"
        + inspect.getsource(_spendable)
        + "\n"
        + inspect.getsource(_series)
    )
    checks_src = textwrap.dedent(inspect.getsource(alpha_checks))
    book_src = textwrap.dedent(inspect.getsource(_build_strategy_class))
    sell_catalog_src = ""
    for node in ast.parse(module_src).body:
        targets = node.targets if isinstance(node, ast.Assign) else [getattr(node, "target", None)]
        if any(getattr(target, "id", "") == "SELL_RULE_CATALOG" for target in targets):
            sell_catalog_src = ast.get_source_segment(module_src, node) or ""
            break
    sell_src = "\n\n".join(
        [sell_catalog_src.rstrip(), inspect.getsource(signals._sell_strategies).rstrip(), inspect.getsource(_fresh_sells).rstrip()]
    )
    return "\n\n".join(
        [
            "# ===== 1. 运行参数与依赖 =====\n" + header.rstrip(),
            "# ===== 2. 四条买入规则目录（硬条件 / 辅助条件 / 止损 / 离场）=====\n" + catalog_src.rstrip(),
            "# ===== 3. 买入判定：硬条件全中，辅助条件按门槛 =====\n" + checks_src.rstrip(),
            "# ===== 4. 执行引擎：默认收盘确认、下个交易日开盘成交，含旧收盘口径对照 =====\n" + book_src.rstrip(),
            "# ===== 5. 四条卖出规则：任一条当天刚成立，持仓整笔清仓 =====\n" + sell_src,
        ]
    ) + "\n"


def _stakes(sleeves: list[str], total: float = CASH) -> list[float]:
    """Each sleeve's share of the book, split evenly across the names in that sleeve."""
    from app.services.review import SLEEVE_PCT

    counts = {key: sleeves.count(key) for key in SLEEVE_PCT}
    cents = int(round(total * 100))
    return [
        (cents * SLEEVE_PCT[sleeve] // 100 // counts[sleeve]) / 100
        for sleeve in sleeves
    ]


def freeze_backtest_data(
    db: Session, market: str, start: date | None = None, end: date | None = None,
    *, include_index: bool = True, symbols: list[str] | tuple[str, ...] | None = None,
) -> BacktestSnapshot:
    from app.services import market_bars
    from app.services.review import sleeve_choices, sleeve_of
    from app.services.trading_sessions import completed_session

    if start and end and start > end:
        raise ValueError("开始日期不能晚于结束日期")
    if market not in MARKET_TIMEZONES:
        raise ValueError("回测仅支持美股、A股和港股")
    completed = completed_session(market) if market == "hk" else market_bars.last_session(market)
    if completed is None:
        raise ValueError("无法确认已收盘交易日，未使用未完成日线")
    through = min(completed, end) if end else completed
    if start and start > through:
        raise ValueError("所选开始日期晚于最近已收盘交易日")
    symbols = _resolve_symbols(db, market, symbols)
    names = {
        row.symbol: row.name for row in db.query(SymbolMeta).filter(SymbolMeta.symbol.in_(symbols)).all()
    } if symbols else {}
    chosen = sleeve_choices(db, get_settings().default_portfolio_id)
    sleeves = tuple("even" if len(symbols) < 4 else sleeve_of(symbol, chosen) for symbol in symbols)
    total = _MARKET_CASH.get(market, CASH)
    each = int(total * _EVEN_SHARE * 100) // max(len(symbols), 1) / 100
    stakes = tuple([each] * len(symbols) if len(symbols) < 4 else _stakes(list(sleeves), total))
    histories = {}
    errors = {}
    invalid_counts = {}
    source_warnings = {}
    for symbol in symbols:
        try:
            bars, invalid, warnings = normalize_bars(_backtest_bars(db, symbol, end=through), end=through)
            histories[symbol] = bars
            invalid_counts[symbol] = invalid
            source_warnings[symbol] = warnings
            if invalid:
                errors[symbol] = "存在不完整或不唯一日线，未使用补造价格回测"
            elif not bars:
                errors[symbol] = "没有已收盘的完整日线，请先回填数据"
        except Exception as exception:
            histories[symbol] = []
            invalid_counts[symbol] = 0
            source_warnings[symbol] = []
            errors[symbol] = str(exception) if isinstance(exception, ValueError) else "日线没有取到"
            logger.warning("冻结回测日线失败 %s: %s", symbol, exception)
    actual_start = start
    if actual_start is None:
        ready_dates = [bars[WARMUP_BARS]["d"] for bars in histories.values() if len(bars) > WARMUP_BARS]
        if ready_dates:
            actual_start = date.fromisoformat(max(ready_dates))
        else:
            first_dates = [bars[0]["d"] for bars in histories.values() if bars]
            actual_start = date.fromisoformat(min(first_dates)) if first_dates else None
    index_bars = []
    if include_index and market == "us" and symbols:
        try:
            index_bars, invalid, _ = normalize_bars(_backtest_bars(db, _US_INDEX, end=through), end=through)
            if invalid:
                index_bars = []
        except Exception as exception:
            logger.warning("冻结基准日线失败 %s: %s", _US_INDEX, exception)
    fingerprint = data_fingerprint({
        "market": market,
        "symbols": symbols,
        "names": names,
        "sleeves": sleeves,
        "stakes": stakes,
        "histories": histories,
        "errors": errors,
        "invalid_counts": invalid_counts,
        "index_bars": index_bars,
        "through": through.isoformat(),
        "metadata": data_version(db, market, [symbol for symbol in symbols if _uses_market_store(symbol)]),
    })
    return BacktestSnapshot(
        market=market, symbols=symbols, names=names, histories=histories, errors=errors,
        invalid_counts=invalid_counts, source_warnings=source_warnings, sleeves=sleeves, stakes=stakes,
        total=total, idle=round(total - sum(stakes), 2), start=actual_start, end=through,
        requested_start=start, requested_end=end, data_version=fingerprint, index_bars=index_bars,
    )


def _engine_kwargs(market: str, symbol: str, cash: float, options: BacktestOptions) -> dict:
    from app.services.trading_sessions import _calendar

    kwargs = {
        "initial_cash": cash,
        "symbols": symbol,
        "history_depth": HISTORY_DEPTH,
        "warmup_period": 0,
        "show_progress": False,
        "timezone": MARKET_TIMEZONES.get(market, "UTC"),
        "volume_limit_pct": 0.05,
        "trading_calendar": [stamp.date() for stamp in _calendar(market).sessions],
    }
    if market == "cn":
        kwargs.update(
            broker_profile="cn_stock_t1_low_fee",
            commission_rate=_CN_COMMISSION,
            min_commission=0.0,
            stamp_tax_rate=0.0 if is_etf(symbol) else _CN_STAMP_TAX,
            transfer_fee_rate=0.000005,
            slippage={"type": "percent", "value": 0.0001 * options.slippage_multiplier},
        )
    else:
        kwargs.update(
            commission_rate=0.0005,
            min_commission=1.0,
            lot_size=1,
            t_plus_one=False,
            slippage={"type": "percent", "value": _US_SLIPPAGE * options.slippage_multiplier},
        )
    return kwargs


def _result_curve(result, start: date | None, end: date | None, market: str | None = None) -> dict[str, float]:
    values = {}
    for stamp, value in result.equity_curve.items():
        day = _trade_day(stamp, market)
        if (start is None or day >= start.isoformat()) and (end is None or day <= end.isoformat()):
            if math.isfinite(float(value)):
                values[day] = float(value)
    return values


def _one(
    db: Session,
    symbol: str,
    name: str | None,
    market: str,
    start: date | None,
    end: date | None,
    cash: float,
    mood: dict | None = None,
    risk_base: float | None = None,
    *,
    options: BacktestOptions | None = None,
    frozen_bars: list[dict] | None = None,
    source_error: str = "",
) -> dict:
    options = options or BacktestOptions()
    item = {
        "symbol": symbol,
        "name": name,
        "bars": 0,
        "return_pct": None,
        "max_drawdown_pct": None,
        "closed_trades": 0,
        "win_rate": None,
        "end_value": None,
        "cash": round(float(cash), 2),
        "pnl": None,
        "total_fees": None,
        "rule": "",
        "error": "",
        "trades": [],
        # Working data for the book-level tables; dropped before the payload is returned.
        "curve": {},
        "closes": {},
        "cycles": [],
        "hold_curve": {},
        "warnings": [],
    }
    if source_error:
        item["error"] = source_error
        return item
    try:
        bars = frozen_bars if frozen_bars is not None else _backtest_bars(db, symbol, end=end)
        bars, invalid, warnings = normalize_bars(bars, end=end)
        if invalid:
            raise ValueError("；".join(warnings))
        item["warnings"].extend(warnings)
        frame = _frame(symbol, bars)
    except ValueError as exc:
        item["error"] = str(exc)
        return item
    except Exception as exc:
        logger.warning("回测日线失败 %s: %s", symbol, exc)
        item["error"] = "日线没有取到"
        return item
    if frame.empty or "date" not in frame.columns:
        item["error"] = "全市场数据库中没有该标的日线，请先回填数据" if _uses_market_store(symbol) else "日线不足，没有重跑"
        return item
    window = _in_window(frame, start, end)
    item["bars"] = len(window)
    item["closes"] = {str(day)[:10]: float(close) for day, close in zip(window["date"], window["close"])}
    if len(frame) < 40:
        item["error"] = "日线不足，没有重跑"
        return item
    if (start or end) and window.empty:
        item["error"] = "这一段没有日线"
        return item
    import akquant as aq

    try:
        strategy_class = type("ConfiguredBookStrategy", (_Strategy,), {
            "risk_base": float(risk_base or 0), "signal_execution": options.execution,
        })
        strategy = strategy_class()
        kwargs = {"data": frame, "strategy": strategy, **_engine_kwargs(market, symbol, cash, options)}
        if start is not None:
            kwargs["start_time"] = start.isoformat()
        if end is not None:
            kwargs["end_time"] = end.isoformat()
        result = aq.run_backtest(**kwargs)
        hold_class = type("ConfiguredHoldStrategy", (_HoldStrategy,), {"signal_execution": options.execution})
        hold_result = aq.run_backtest(**{**kwargs, "strategy": hold_class()})
        item["hold_curve"] = _result_curve(hold_result, start, end, market)
        hold_orders = hold_result.orders_df
        if hold_orders is not None and not hold_orders.empty:
            failed = sum(str(value).rsplit(".", 1)[-1].lower() == "rejected" for value in hold_orders["status"])
            if failed:
                item["warnings"].append(f"买入不动基准有 {failed} 笔拒单，后续按已知收盘价重试，未假造首日成交")
    except Exception as exc:
        logger.warning("AKQuant 失败 %s: %s", symbol, exc)
        item["error"] = "回测没有跑完"
        return item
    metrics = result.metrics
    item["total_fees"] = _round(_metric(metrics, "total_commission"), 2)
    item["return_pct"] = _metric(metrics, "total_return_pct")
    item["max_drawdown_pct"] = _metric(metrics, "max_drawdown_pct")
    item["closed_trades"] = int(_metric(metrics, "closed_trade_count") or 0)
    item["win_rate"] = _metric(metrics, "win_rate") if item["closed_trades"] else None
    item["end_value"] = _metric(metrics, "end_market_value")
    if item["end_value"] is not None:
        item["pnl"] = round(item["end_value"] - item["cash"], 2)
    orders = result.orders_df
    if orders is not None and not orders.empty and "tag" in orders.columns:
        tags = [str(tag) for tag in orders["tag"].tolist() if tag]
        if tags:
            rule = max(set(tags), key=tags.count)
            item["rule"] = RULE_NAME.get(rule, rule)
    if not item["rule"]:
        item["rule"] = "没有触发"
    try:
        item["trades"] = _trade_rows(symbol, result, bars, mood or {}, execution=options.execution, fills=strategy.fill_log)
        item["curve"] = _result_curve(result, start, end, market)
        item["cycles"] = _cycle_rows(result, frame, execution=options.execution, fills=strategy.fill_log)
        rows = _compare_row("", "", list(item["curve"].values()), cash, options.risk_free_rate_pct)
        if item["curve"]:
            item["end_value"] = round(list(item["curve"].values())[-1], 2)
            item["pnl"] = round(item["end_value"] - cash, 2)
            item["return_pct"] = rows["return_pct"]
            item["max_drawdown_pct"] = rows["max_drawdown_pct"]
        if orders is not None and not orders.empty and "status" in orders.columns:
            rejected = sum(str(value).lower() == "rejected" for value in orders["status"])
            pending = sum(str(value).lower() in {"new", "partially_filled", "accepted"} for value in orders["status"])
            if rejected:
                item["warnings"].append(f"{rejected} 笔订单被撮合器拒绝，未按虚拟成交计收益")
            if pending:
                item["warnings"].append(f"区间结束有 {pending} 笔未完成订单，未假设期末成交")
    except Exception as exc:
        logger.warning("回测统计失败 %s: %s", symbol, exc)
        item["error"] = "回测统计没有完成，不能作为完整收益比较"
    return item


def _primary_rule(tag: str) -> str:
    """The rule that led a cycle, read back from the first buy's tag (rule names joined by 、)."""
    by_name = {name: rule for rule, name in RULE_NAME.items()}
    rules = [by_name[part] for part in str(tag or "").split("、") if part in by_name]
    for rule in _PRIORITY:
        if rule in rules:
            return rule
    return ""


def _cycle_rows(
    result, frame: pd.DataFrame, *, execution: str = "current_close", fills: list[dict] | None = None
) -> list[dict]:
    """One row per flat-to-flat round, with its risk (1R), result in R, and how far price went
    against and for it while held. Excursions are measured from the first entry price, so adding
    to a winner does not move the reference."""
    market = market_of(str(frame["symbol"].iloc[0])) if not frame.empty else "us"
    days = [str(day)[:10] for day in frame["date"]]
    bars = [
        {"h": float(high), "l": float(low), "c": float(close)}
        for high, low, close in zip(frame["high"], frame["low"], frame["close"])
    ]
    events = _fill_events(result, fills, market)
    cycles: list[dict] = []
    held = 0.0
    current = None
    for event in events:
        day, side, qty, price, tag = event["day"], event["side"], event["quantity"], event["price"], event["tag"]
        if side == "buy":
            if held <= 1e-6:
                current = {"start": day, "signal": event["signal"], "end": "", "rule": _primary_rule(tag), "entry": price}
                cycles.append(current)
            held += qty
        elif current:
            held -= qty
            if held <= 1e-6:
                held = 0.0
                current["end"] = day
                current = None
    trades = getattr(result, "trades_df", None)
    lots = [] if trades is None or trades.empty else [
        (
            _trade_day(row.entry_time, market),
            float(row.pnl or 0),
            float(row.commission or 0),
            float(row.net_pnl or 0),
            float(row.quantity or 0),
        )
        for row in trades.itertuples(index=False)
    ]
    rows = []
    for cycle in cycles:
        # 还没清仓的那一轮不统计：结果没出来。
        if not cycle["end"] or not cycle["rule"] or cycle["start"] not in days:
            continue
        first = days.index(cycle["start"])
        last = bisect.bisect_right(days, cycle["end"]) - 1
        signal_index = bisect.bisect_right(days, cycle["signal"]) - 1
        if signal_index < 0:
            continue
        atrs = wilder_atr(bars[max(0, signal_index - HISTORY_DEPTH + 1) : signal_index + 1])
        distance = _stop_multiple(cycle["rule"]) * (atrs[-1] if atrs else 0.0)
        if distance <= 0 or last <= first:
            continue
        mine = [lot for lot in lots if cycle["start"] <= lot[0] <= cycle["end"]]
        net = sum(lot[3] for lot in mine)
        span = bars[first:last] if execution == "next_open" else bars[first + 1 : last + 1]
        if not span:
            continue
        rows.append(
            {
                "rule": cycle["rule"],
                "gross": sum(lot[1] for lot in mine),
                "commission": sum(lot[2] for lot in mine),
                "net": net,
                # 每一笔平仓各算一次：这笔净盈亏 ÷（止损距离 × 这笔的股数）。
                # 不按整轮算，否则加过仓的盈利轮分母更大，分批的规则会被系统性压低。
                "lot_r": [lot[3] / (distance * lot[4]) for lot in mine if lot[4] > 0],
                "held": last - first,
                "mae": max(0.0, cycle["entry"] - min(bar["l"] for bar in span)) / distance,
                "mfe": max(0.0, max(bar["h"] for bar in span) - cycle["entry"]) / distance,
            }
        )
    return rows


def _quantile(values: list[float], share: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    spot = (len(ordered) - 1) * share
    low = int(spot)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (spot - low)


def _rule_tables(cycles: list[dict]) -> tuple[list[dict], list[dict]]:
    """Per-rule result table and per-rule excursion table, each with a closing 全部 row."""
    groups = [(RULE_NAME[rule], _stop_multiple(rule), [c for c in cycles if c["rule"] == rule]) for rule in _PRIORITY]
    groups.append(("全部", None, cycles))
    results, excursions = [], []
    for name, stop_atr, rows in groups:
        if not rows:
            continue
        wins = [row for row in rows if row["net"] > 0]
        losses = [row for row in rows if row["net"] <= 0]
        avg_win = sum(row["net"] for row in wins) / len(wins) if wins else None
        avg_loss = sum(row["net"] for row in losses) / len(losses) if losses else None
        lot_r = [value for row in rows for value in row["lot_r"]]
        results.append(
            {
                "rule": name,
                "cycles": len(rows),
                "lots": len(lot_r),
                "win_rate": round(len(wins) / len(rows) * 100, 1),
                "payoff": round(avg_win / abs(avg_loss), 2) if avg_win is not None and avg_loss else None,
                "expect_r": round(sum(lot_r) / len(lot_r), 3) if lot_r else None,
                "held": round(sum(row["held"] for row in rows) / len(rows), 1),
                "gross": round(sum(row["gross"] for row in rows), 2),
                "commission": round(sum(row["commission"] for row in rows), 2),
                "net": round(sum(row["net"] for row in rows), 2),
            }
        )
        touched = [row for row in rows if row["mae"] >= 1]
        excursions.append(
            {
                "rule": name,
                "stop_atr": stop_atr,
                "cycles": len(rows),
                "wins": len(wins),
                "win_mae_p50": _round(_quantile([row["mae"] for row in wins], 0.5), 2),
                "win_mae_p75": _round(_quantile([row["mae"] for row in wins], 0.75), 2),
                "win_mae_max": _round(max((row["mae"] for row in wins), default=None), 2),
                "loss_mfe_p50": _round(_quantile([row["mfe"] for row in losses], 0.5), 2),
                "touched": len(touched),
                "touched_won": sum(1 for row in touched if row["net"] > 0),
                "reach_15": round(sum(1 for row in rows if row["mfe"] >= 1.5) / len(rows) * 100, 0),
                "reach_25": round(sum(1 for row in rows if row["mfe"] >= 2.5) / len(rows) * 100, 0),
            }
        )
    return results, excursions


def _carried(days: list[str], curve: dict[str, float], start: float) -> list[float]:
    """The curve on every day of the axis; days without a value keep the last one."""
    values = []
    last = start
    for day in days:
        last = curve.get(day, last)
        values.append(last)
    return values


def _compare_row(label: str, note: str, values: list[float], start: float, risk_free_rate_pct: float = 0.0) -> dict:
    """Marked-to-market returns, explicit same-currency risk-free reference and drawdown."""
    row = {
        "label": label,
        "note": note,
        "end_value": None,
        "pnl": None,
        "return_pct": None,
        "annual_pct": None,
        "sharpe": None,
        "max_drawdown_pct": None,
        "calmar": None,
    }
    if len(values) < 2 or start <= 0:
        return row
    series = [start, *values]
    moves = [after / before - 1 for before, after in zip(series, series[1:]) if before > 0]
    average = sum(moves) / len(moves)
    daily_reference = (1 + risk_free_rate_pct / 100) ** (1 / 252) - 1
    spread = (sum((move - average) ** 2 for move in moves) / (len(moves) - 1)) ** 0.5
    peak = series[0]
    deepest = 0.0
    for value in series:
        peak = max(peak, value)
        deepest = max(deepest, 1 - value / peak)
    annual = (values[-1] / start) ** (252 / len(values)) - 1
    row.update(
        end_value=round(values[-1], 2),
        pnl=round(values[-1] - start, 2),
        return_pct=round((values[-1] / start - 1) * 100, 2),
        annual_pct=round(annual * 100, 2),
        sharpe=round((average - daily_reference) / spread * 252**0.5, 2) if spread > 0 else None,
        max_drawdown_pct=round(deepest * 100, 2),
        calmar=round(annual / deepest, 2) if deepest > 0 else None,
    )
    return row


def _metric(metrics, name: str):
    value = getattr(metrics, name, None)
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def _round(value, digits: int):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return round(number, digits)


def _mood(db: Session, market: str, start: date | None, end: date | None) -> dict[str, dict]:
    """Saved whole-market close. The same daily series as the breadth chart. Missing days stay absent."""
    book = {"us": "us_all", "cn": "cn_all"}.get(market)
    if book is None:
        return {}
    query = db.query(BreadthDay).filter(BreadthDay.market == market, BreadthDay.book == book)
    if start is not None:
        query = query.filter(BreadthDay.bar_date >= date.fromordinal(start.toordinal() - 10))
    if end is not None:
        query = query.filter(BreadthDay.bar_date <= end)
    return {
        row.bar_date.isoformat(): {
            "arms": _round(row.arms, 2),
            "above_ma20": _round(row.above_ma20, 1),
            "advancers": int(row.advancers or 0),
            "decliners": int(row.decliners or 0),
        }
        for row in query
    }


def _context(bars: list[dict], signal: str, mood: dict) -> dict:
    prefix = [{**bar, "dol": bar.get("dol", bar["c"] * bar["v"])} for bar in bars if bar["d"] <= signal][-HISTORY_DEPTH:]
    measured = _measure(prefix, None) if len(prefix) >= 21 else None
    stats = measured or {}
    tone = mood.get(signal) or {}
    vs = stats.get("vs_ma20")
    return {
        "rsi": _round(stats.get("rsi"), 1),
        "mom": _round(stats.get("mom"), 2),
        "ma20": _round(stats.get("ma20"), 2),
        "vs_ma20": None if vs is None else round(float(vs) * 100, 1),
        "arms": tone.get("arms"),
        "above_ma20": tone.get("above_ma20"),
        "advancers": tone.get("advancers"),
        "decliners": tone.get("decliners"),
    }


def _trade_moment(value) -> datetime | None:
    text = str(value if value is not None else "").strip()
    if not text or text.lower() in {"nan", "nat", "none"}:
        return None
    try:
        if text[0].isdigit() and "-" not in text[:10]:
            stamp = int(text)
            moment = pd.Timestamp(stamp, unit="ns", tz="UTC") if stamp > 10**14 else pd.NaT
        else:
            moment = pd.Timestamp(value)
        if pd.isna(moment):
            return None
        if moment.tzinfo is None:
            moment = moment.tz_localize("UTC")
        return moment.to_pydatetime(warn=False)
    except (ValueError, TypeError, OverflowError):
        return None


def _trade_day(value, market: str | None = None) -> str:
    moment = _trade_moment(value)
    if moment is not None:
        if market in MARKET_TIMEZONES:
            moment = moment.astimezone(ZoneInfo(MARKET_TIMEZONES[market]))
        return moment.date().isoformat()
    text = str(value or "").strip()
    return "" if not text or text.lower() in {"nan", "nat", "none"} else text[:10]


def _trade_clock(value) -> str:
    moment = _trade_moment(value)
    if moment is None:
        return ""
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _fill_events(result, fills: list[dict] | None, market: str) -> list[dict]:
    events = []
    if fills:
        for record in sorted(fills, key=lambda record: record["timestamp"]):
            events.append({
                "day": _trade_day(record["timestamp"], market),
                "signal": _trade_day(record["signal_timestamp"], market),
                "side": record["side"],
                "quantity": record["quantity"],
                "price": record["price"],
                "tag": record["tag"],
            })
        return events
    orders = getattr(result, "orders_df", None)
    if orders is None or orders.empty:
        return []
    sort_key = "updated_at" if "updated_at" in orders.columns else "created_at"
    for order in orders.sort_values(sort_key).itertuples(index=False):
        quantity = float(getattr(order, "filled_quantity", 0) or 0)
        if quantity <= 0:
            continue
        events.append({
            "day": _trade_day(getattr(order, "updated_at", order.created_at), market),
            "signal": _trade_day(order.created_at, market),
            "side": str(order.side).lower(),
            "quantity": quantity,
            "price": float(order.avg_price),
            "tag": str(order.tag or ""),
        })
    return events


def _signal_rules(bars: list[dict], signal: str, symbol: str) -> list[dict]:
    """The buy rules ready on the signal day, with each hard/aux condition's pass-fail."""
    prefix = [bar for bar in bars if bar["d"] <= signal][-HISTORY_DEPTH:]
    if len(prefix) < 25:
        return []
    closes = [bar["c"] for bar in prefix]
    packs = _alpha_strategies(prefix, _rsi(closes), _stop_candle(prefix), is_etf(symbol), with_conditions=True)
    return [
        {
            "name": pack["name"],
            "need": pack.get("need", 0),
            "opt_hits": pack.get("opt_hits", 0),
            "core": pack.get("core", []),
            "optional": pack.get("optional", []),
        }
        for pack in packs
        if pack.get("ready")
    ]


def _trade_rows(
    symbol: str, result, bars: list[dict], mood: dict, *, execution: str = "current_close", fills: list[dict] | None = None
) -> list[dict]:
    frame = getattr(result, "trades_df", None)
    if frame is None or getattr(frame, "empty", True):
        return []
    rows = []
    market = market_of(symbol)
    events = _fill_events(result, fills, market)
    dates = [bar["d"] for bar in bars]
    for trade in frame.itertuples(index=False):
        fill = _trade_day(trade.entry_time, market)
        exit_day = _trade_day(getattr(trade, "exit_time", None), market)
        entry_tag = str(getattr(trade, "entry_tag", "") or "")
        exit_tag = str(getattr(trade, "exit_tag", "") or "")
        buy = next((event for event in events if event["side"] == "buy" and event["day"] == fill and event["tag"] == entry_tag), None)
        sell = next((event for event in events if event["side"] == "sell" and event["day"] == exit_day and event["tag"] == exit_tag), None)
        previous = bisect.bisect_left(dates, fill) - 1
        previous_exit = bisect.bisect_left(dates, exit_day) - 1
        signal = buy["signal"] if buy else (fill if execution == "current_close" else dates[previous] if previous >= 0 else "")
        exit_signal = sell["signal"] if sell else (exit_day if execution == "current_close" else dates[previous_exit] if previous_exit >= 0 else "")
        row = {
            "symbol": symbol,
            "entry": fill,
            "exit": exit_day,
            "entry_at": _trade_clock(trade.entry_time),
            "exit_at": _trade_clock(getattr(trade, "exit_time", None)),
            "entry_price": _round(getattr(trade, "entry_price", None), 4),
            "exit_price": _round(getattr(trade, "exit_price", None), 4),
            "qty": _round(getattr(trade, "quantity", None), 4),
            "commission": _round(getattr(trade, "commission", None), 2),
            "pnl": _round(getattr(trade, "net_pnl", None), 2),
            "signal": signal,
            "exit_signal": exit_signal,
            "rule": entry_tag,
            "exit_rule": exit_tag,
            "return_pct": _round(getattr(trade, "return_pct", None), 2),
            "held": int(getattr(trade, "duration_bars", 0) or 0),
        }
        if signal:
            row.update(_context(bars, signal, mood))
            row["signal_rules"] = _signal_rules(bars, signal, symbol)
        rows.append(row)
    return rows


def run_book_backtest(
    db: Session, market: str, start: date | None = None, end: date | None = None,
    *, options: BacktestOptions | None = None, snapshot: BacktestSnapshot | None = None,
    use_cache: bool = True, include_index: bool = True,
    symbols: list[str] | tuple[str, ...] | None = None,
) -> dict:
    from app.services.review import SLEEVE_LABEL, SLEEVE_PCT

    options = options or BacktestOptions()
    snapshot = snapshot or freeze_backtest_data(
        db, market, start, end, include_index=include_index, symbols=symbols,
    )
    if market != snapshot.market:
        raise ValueError("冻结数据与回测市场不一致")
    start = start or snapshot.start
    end = min(end, snapshot.end) if end else snapshot.end
    if start and start > end:
        raise ValueError("所选开始日期晚于最近已收盘交易日")
    now = time.time()
    symbols = snapshot.symbols
    even_split = len(symbols) < 4
    sleeves = snapshot.sleeves
    total = snapshot.total
    key = (
        f"{market}|{total}|{start.isoformat() if start else ''}|{end.isoformat() if end else ''}"
        f"|v2|{snapshot.data_version}|{options.execution}|{options.risk_free_rate_pct}|{options.slippage_multiplier}|{include_index}"
    )
    cached = _cache.get(key)
    if use_cache and cached and now - cached[0] < _CACHE_SECONDS:
        return cached[1]
    names = snapshot.names
    profile = (
        f"买卖佣金各 {_CN_COMMISSION * 100:.2f}%（没有最低收费），卖出印花税 {_CN_STAMP_TAX * 100:.2f}%（ETF 不收），过户费 0.0005%，滑点 {0.01 * options.slippage_multiplier:g}%，T+1，一手 100 股，单日成交量上限 5%"
        if market == "cn"
        else f"佣金 0.05%（每笔最低 1），每笔成交滑点 {_US_SLIPPAGE * 100 * options.slippage_multiplier:g}%，没有印花税，可以当日买卖，单日成交量上限 5%"
    )
    mood = _mood(db, market, start, end) if symbols else {}
    stakes = snapshot.stakes
    items = []
    coverage = []
    warnings = []
    if snapshot.requested_end and snapshot.requested_end > snapshot.end:
        warnings.append(f"结束日已截到最近已完成交易日 {snapshot.end.isoformat()}，不使用未收盘或未来日线")
    for symbol, sleeve, stake in zip(symbols, sleeves, stakes):
        quality = coverage_row(snapshot, symbol, start, end)
        item = _one(
            db, symbol, names.get(symbol), market, start, end, stake, mood, risk_base=total,
            options=options,
            frozen_bars=[bar for bar in snapshot.histories.get(symbol, []) if bar["d"] <= end.isoformat()],
            source_error=snapshot.errors.get(symbol, ""),
        )
        quality["error"] = quality["error"] or item.get("error", "")
        quality["warnings"].extend(item.pop("warnings", []))
        quality["complete"] = quality["complete"] and not quality["error"]
        coverage.append(quality)
        warnings.extend(f"{symbol}：{message}" for message in quality["warnings"])
        if quality["error"]:
            warnings.append(f"{symbol}：{quality['error']}")
        item["sleeve"] = "平分" if even_split else SLEEVE_LABEL[sleeve]
        items.append(item)
    # 不分给任何标的的那部分（至少 20%）全程是现金，不赚不亏。
    idle = snapshot.idle
    counts = {name: sleeves.count(name) for name in SLEEVE_PCT}
    if even_split:
        split = (
            f"持仓与清仓共 {len(symbols)} 只，不足 4 只时不分核心卫星，"
            f"平分 {_EVEN_SHARE * 100:.0f}%，每只 {stakes[0]:,.0f}" if symbols else "没有可跑的标的"
        )
    else:
        split = "；".join(
            f"{SLEEVE_LABEL[name]} {counts[name]} 只平分 {SLEEVE_PCT[name]}%，每只 {total * SLEEVE_PCT[name] / 100 / counts[name]:,.0f}"
            for name in SLEEVE_PCT
            if counts[name]
        )
    ran = [item for item in items if item.get("end_value") is not None]
    complete = bool(items) and len(ran) == len(items) and all(row["complete"] for row in coverage)
    end_value = None
    pnl = None
    return_pct = None
    if complete:
        end_value = round(
            idle
            + sum(
                float(item["end_value"])
                for item in items
            ),
            2,
        )
        pnl = round(end_value - total, 2)
        return_pct = round(pnl / total * 100, 2)

    # ---- 对照：同一批标的买入不动、指数买入不动 ----
    curves = [item.pop("curve") for item in items]
    for item in items:
        item.pop("closes")
    hold_curves = [item.pop("hold_curve", {}) for item in items]
    cycles = [cycle for item in items for cycle in item.pop("cycles")]
    try:
        days = session_days(market, start, end) if start else []
    except ValueError as exception:
        days = []
        complete = False
        warnings.append(str(exception))
    if complete and not all(set(days).issubset(curve) for curve in [*curves, *hold_curves]):
        complete = False
        warnings.append("策略或基准净值序列不完整，未以前值掩盖缺失的回测结果")
    if not complete:
        end_value = pnl = return_pct = None
        if items:
            warnings.append("存在日线、预热或计算缺口，总组合指标不可比较；未把失败标的的本金伪装成现金")
    compare = []
    if complete and len(days) >= 2:
        invested = total - idle
        cash_note = f"留 {idle:,.0f} 现金不动"

        def book(series_list: list[dict[str, float]]) -> list[float]:
            columns = [_carried(days, series, stake) for series, stake in zip(series_list, stakes)]
            return [idle + sum(column[i] for column in columns) for i in range(len(days))]

        compare.append(_compare_row("按规则买卖", f"本页的回测结果，{cash_note}", book(curves), total, options.risk_free_rate_pct))
        compare.append(
            _compare_row(
                "同一批标的买入不动",
                f"每只同样本金，首评价日收盘提交买单，按所选口径成交后不再动；同撮合器、佣金税费、滑点、成交量限制，{cash_note}",
                book(hold_curves),
                total,
                options.risk_free_rate_pct,
            )
        )
        held = _index_hold_curve(snapshot, start, end, invested, options, days) if include_index else {}
        if include_index and market == "us" and not held:
            warnings.append(f"{_US_INDEX} 对照日线、预热或撮合结果不完整，未展示该基准，不以零收益替代")
        if held:
            compare.append(
                _compare_row(
                    f"{_US_INDEX} 买入不动",
                    f"用 {invested:,.0f} 提交标普500 ETF 买单，按所选口径成交；同佣金、滑点与成交量限制，{cash_note}",
                    [idle + held[day] for day in days],
                    total,
                    options.risk_free_rate_pct,
                )
            )
    rule_stats, excursions = _rule_tables(cycles)
    lots = [trade for item in items for trade in item["trades"] if trade.get("pnl") is not None]
    fees = round(sum(float(trade.get("commission") or 0) for trade in lots), 2)
    net = round(sum(float(trade["pnl"]) for trade in lots), 2)
    cost = {
        "trades": len(lots),
        "gross": round(net + fees, 2),
        "commission": fees,
        "net": net,
        "share_pct": round(fees / (net + fees) * 100, 1) if net + fees > 0 else None,
        "total_fees": round(sum(item["total_fees"] for item in items), 2)
        if complete and all(item.get("total_fees") is not None for item in items) else None,
    }
    if start and end:
        span = f"{start.isoformat()} 至 {end.isoformat()}"
    elif start:
        span = f"{start.isoformat()} 起"
    elif end:
        span = f"截止 {end.isoformat()}"
    else:
        span = "全部已有日线"
    payload = {
        "engine": "AKQuant",
        "market": market,
        "currency": MARKET_CURRENCIES.get(market, "USD"),
        "execution": options.execution,
        "risk_free_rate_pct": options.risk_free_rate_pct,
        "slippage_multiplier": options.slippage_multiplier,
        "warmup_bars": WARMUP_BARS,
        "data_version": snapshot.data_version,
        "complete": complete,
        "coverage": coverage,
        "warnings": list(dict.fromkeys(warnings)),
        "closed_cycles": len(cycles),
        "requested_start": snapshot.requested_start,
        "requested_end": snapshot.requested_end,
        "profile": profile,
        "cash": total,
        "idle_cash": idle,
        "start": start,
        "end": end,
        "note": (
            f"{span}。仅回测持仓与已清仓标的，不加入观察名单。普通股票日线直接读取全市场数据库，ETF 沿用原日线数据源。总资金 {total:,.0f}。{split}；剩下 {idle:,.0f} 留作现金不动"
            + (f"，{len(items) - len(ran)} 只未跑成，组合指标不作完整收益展示" if items and len(ran) < len(items) else "")
            + ("。默认收盘生成信号、当天收盘撮合，可能偏乐观，不保证可复现实盘成交" if options.execution == "current_close" else "。对照口径：收盘生成信号，下一根已收盘日线的开盘价撮合，不保证成交")
            + f"。预热 {WARMUP_BARS} 根不交易、不计入所选评价期；ATR 锁定信号日，止损锚定真实首笔成交价。四条规则和优先顺序固定，清仓成交后暂停5个交易日。无风险年化参考 {options.risk_free_rate_pct:g}%（用户设定同币种口径，不是自动读取美债）。股票池与资金分配在运行时冻结，各标的资金独立，不共用闲置资金。日线时间戳不是分钟成交时间；未单独建立分红/拆股流水，不能保证ETF含息总回报。税费采用当前统一假设，并非历史逐日税率。港股费用及整手单位仍沿用原有假设，需另行校准。结果不进累计盈亏。"
        ),
        "end_value": end_value,
        "pnl": pnl,
        "return_pct": return_pct,
        "compare": compare,
        "rule_stats": rule_stats,
        "excursions": excursions,
        "cost": cost,
        "items": items,
    }
    if use_cache:
        if len(_cache) >= 64:
            _cache.clear()
        _cache[key] = (time.time(), payload)
    return payload


def _index_hold_curve(
    snapshot: BacktestSnapshot, start: date | None, end: date, cash: float,
    options: BacktestOptions, days: list[str],
) -> dict[str, float]:
    if snapshot.market != "us" or not snapshot.index_bars or start is None:
        return {}
    dates = [bar["d"] for bar in snapshot.index_bars]
    if sum(day < start.isoformat() for day in dates) < WARMUP_BARS or not set(days).issubset(dates):
        return {}
    try:
        import akquant as aq

        strategy = type("IndexHoldStrategy", (_HoldStrategy,), {"signal_execution": options.execution})()
        result = aq.run_backtest(
            data=_frame(_US_INDEX, snapshot.index_bars), strategy=strategy,
            start_time=start.isoformat(), end_time=end.isoformat(),
            **_engine_kwargs("us", _US_INDEX, cash, options),
        )
        curve = _result_curve(result, start, end, "us")
        return curve if set(days).issubset(curve) else {}
    except Exception as exception:
        logger.warning("基准买入不动失败 %s: %s", _US_INDEX, exception)
        return {}
