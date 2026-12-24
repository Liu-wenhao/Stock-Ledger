from __future__ import annotations

import math
import statistics
from dataclasses import dataclass
from datetime import date

from sqlalchemy.orm import Session

from app.services.ak_backtest import freeze_backtest_data, run_book_backtest
from app.services.backtest_quality import (
    MARKET_CURRENCIES,
    WARMUP_BARS,
    BacktestOptions,
    coverage_row,
    session_days,
)

MAX_FOLDS = 16
MAX_ENGINE_RUNS = 5000
MIN_FOLD_CYCLES = 5
MIN_HOLDOUT_CYCLES = 5


@dataclass(frozen=True)
class ValidationSettings:
    train_sessions: int = 252
    test_sessions: int = 63
    holdout_sessions: int = 63
    min_closed_cycles: int = 20
    risk_free_rate_pct: float = 0.0

    def __post_init__(self):
        for label, value, minimum, maximum in (
            ("参考训练段", self.train_sessions, 120, 1260),
            ("验证段", self.test_sessions, 20, 252),
            ("最终留出段", self.holdout_sessions, 20, 252),
            ("验证完整周期门槛", self.min_closed_cycles, 5, 500),
        ):
            if not isinstance(value, int) or not minimum <= value <= maximum:
                raise ValueError(f"{label}必须在 {minimum} 至 {maximum} 之间")
        BacktestOptions(execution="next_open", risk_free_rate_pct=self.risk_free_rate_pct)


def split_windows(days: list[str], settings: ValidationSettings) -> tuple[list[dict], dict | None, list[str]]:
    minimum = settings.train_sessions + settings.test_sessions + settings.holdout_sessions
    if len(days) < minimum:
        return [], None, [f"所选区间仅 {len(days)} 个交易日，至少需要 {minimum} 个；建议选择近3年或近5年"]
    development = days[:-settings.holdout_sessions]
    holdout = {"start": days[-settings.holdout_sessions], "end": days[-1]}
    windows = []
    warnings = []
    for offset in range(settings.train_sessions, len(development), settings.test_sessions):
        stop = min(offset + settings.test_sessions, len(development))
        if stop - offset < 20 and windows:
            windows[-1]["test_end"] = development[-1]
            warnings.append("尾部不足20个交易日的验证段已并入上一折，没有丢弃尾部行情")
            break
        windows.append({
            "index": len(windows) + 1,
            "train_start": development[offset - settings.train_sessions],
            "train_end": development[offset - 1],
            "test_start": development[offset],
            "test_end": development[stop - 1],
        })
    if len(windows) > MAX_FOLDS:
        raise ValueError(f"所选区间产生 {len(windows)} 折，超过 {MAX_FOLDS} 折上限；请缩短区间或增加每折验证交易日")
    return windows, holdout, warnings


def evaluation_metrics(payload: dict) -> dict:
    compare = payload.get("compare") or []
    strategy = next((row for row in compare if row["label"] == "按规则买卖"), {})
    baseline = next((row for row in compare if row["label"] == "同一批标的买入不动"), {})
    complete = bool(payload.get("complete")) and bool(strategy) and bool(baseline)
    strategy_return = strategy.get("return_pct") if complete else None
    baseline_return = baseline.get("return_pct") if complete else None
    return {
        "complete": complete,
        "return_pct": strategy_return,
        "baseline_return_pct": baseline_return,
        "excess_return_pct": round(strategy_return - baseline_return, 2)
        if strategy_return is not None and baseline_return is not None else None,
        "max_drawdown_pct": strategy.get("max_drawdown_pct") if complete else None,
        "baseline_drawdown_pct": baseline.get("max_drawdown_pct") if complete else None,
        "sharpe": strategy.get("sharpe") if complete else None,
        "calmar": strategy.get("calmar") if complete else None,
        "closed_cycles": int(payload.get("closed_cycles") or 0),
        "closed_trades": sum(int(row.get("closed_trades") or 0) for row in payload.get("items", [])),
        "fees": (payload.get("cost") or {}).get("total_fees"),
        "rule_stats": payload.get("rule_stats") or [],
        "warnings": payload.get("warnings") or [],
    }


def assessment(folds: list[dict], holdout: dict | None, coverage: list[dict], settings: ValidationSettings) -> dict:
    tests = [fold["test"] for fold in folds]
    excess = [row["excess_return_pct"] for row in tests if row.get("excess_return_pct") is not None]
    positive = sum(value > 0 for value in excess)
    total_cycles = sum(row["closed_cycles"] for row in tests)
    drawdowns = [row["max_drawdown_pct"] for row in tests if row.get("max_drawdown_pct") is not None]
    reasons = []
    if len(folds) < 3:
        reasons.append("不足3个互不重叠的验证折，不能据此判断稳定性")
    evaluated = [row for fold in folds for row in (fold["test"], fold["stress"])]
    if holdout:
        evaluated.extend([holdout["test"], holdout["stress"]])
    if not coverage or not all(row["complete"] for row in coverage) or not all(row["complete"] for row in evaluated):
        reasons.append("日线覆盖、指标预热或撮合结果不完整，缺失收益没有填零")
    if total_cycles < settings.min_closed_cycles:
        reasons.append(f"验证折合计仅 {total_cycles} 个完整周期，少于 {settings.min_closed_cycles} 个样本门槛")
    if any(row["closed_cycles"] < MIN_FOLD_CYCLES for fold in folds for row in (fold["test"], fold["stress"])):
        reasons.append(f"至少一折正常或双倍滑点下不足 {MIN_FOLD_CYCLES} 个完整周期")
    if holdout is None:
        reasons.append("没有可用的独立最终留出段")
    elif holdout["test"]["closed_cycles"] < MIN_HOLDOUT_CYCLES or holdout["stress"]["closed_cycles"] < MIN_HOLDOUT_CYCLES:
        reasons.append(f"最终留出或双倍滑点下不足 {MIN_HOLDOUT_CYCLES} 个完整周期")
    status = "insufficient" if reasons else "consistent"
    if not reasons:
        if positive / len(folds) < 0.6:
            reasons.append("正净超额收益的验证折不足60%")
        if any(fold["stress"].get("excess_return_pct", -math.inf) is None or fold["stress"]["excess_return_pct"] <= 0 for fold in folds):
            reasons.append("双倍滑点下并非每折都保持正净超额收益")
        for label, row in (("最终留出", holdout["test"]), ("最终留出双倍滑点", holdout["stress"])):
            if row["excess_return_pct"] is None or row["excess_return_pct"] <= 0:
                reasons.append(f"{label}没有保持正净超额收益")
            if row["max_drawdown_pct"] is None or row["baseline_drawdown_pct"] is None or row["max_drawdown_pct"] > row["baseline_drawdown_pct"]:
                reasons.append(f"{label}的最大回撤没有优于或持平同池买入不动")
        if reasons:
            status = "needs_review"
        else:
            reasons.append("所选固定规则在本次研究检查中表现较稳；不是统计显著性认证、交易许可或未来收益保证")
    return {
        "status": status,
        "reasons": reasons,
        "total_folds": len(folds),
        "positive_folds": positive,
        "positive_ratio_pct": round(positive / len(folds) * 100, 1) if folds else None,
        "validation_cycles": total_cycles,
        "median_excess_pct": round(statistics.median(excess), 2) if excess else None,
        "worst_drawdown_pct": max(drawdowns) if drawdowns else None,
    }


def run_rolling_validation(
    db: Session, market: str, start: date | None = None, end: date | None = None,
    *, settings: ValidationSettings | None = None,
    symbols: list[str] | tuple[str, ...] | None = None,
) -> dict:
    settings = settings or ValidationSettings()
    snapshot = freeze_backtest_data(db, market, start, end, include_index=False, symbols=symbols)
    coverage = [coverage_row(snapshot, symbol, snapshot.start, snapshot.end) for symbol in snapshot.symbols]
    days = session_days(market, snapshot.start, snapshot.end) if snapshot.start else []
    windows, holdout_window, warnings = split_windows(days, settings)
    if snapshot.requested_end and snapshot.requested_end > snapshot.end:
        warnings.append(f"结束日已截到最近已完成交易日 {snapshot.end.isoformat()}，不使用未收盘或未来日线")
    if not snapshot.symbols:
        warnings.append("没有持仓或已清仓标的，不加入观察名单或全市场选股")
        windows, holdout_window = [], None
    estimated = len(snapshot.symbols) * (len(windows) * 6 + (4 if holdout_window else 0))
    if estimated > MAX_ENGINE_RUNS:
        raise ValueError(f"预计需要 {estimated} 次撮合，超过 {MAX_ENGINE_RUNS} 次单次研究上限；请缩短区间或增加每折验证交易日，未裁剪股票池")

    def evaluate(first: str, last: str, multiplier: float = 1.0) -> dict:
        options = BacktestOptions(
            execution="next_open",
            risk_free_rate_pct=settings.risk_free_rate_pct,
            slippage_multiplier=multiplier,
        )
        payload = run_book_backtest(
            db, market, date.fromisoformat(first), date.fromisoformat(last),
            options=options, snapshot=snapshot, use_cache=False, include_index=False,
        )
        return evaluation_metrics(payload)

    folds = []
    for window in windows:
        folds.append({
            **window,
            "training": evaluate(window["train_start"], window["train_end"]),
            "test": evaluate(window["test_start"], window["test_end"]),
            "stress": evaluate(window["test_start"], window["test_end"], 2.0),
        })
    holdout = None
    if holdout_window:
        holdout = {
            **holdout_window,
            "test": evaluate(holdout_window["start"], holdout_window["end"]),
            "stress": evaluate(holdout_window["start"], holdout_window["end"], 2.0),
        }
    warnings.extend(f"{row['symbol']}：{message}" for row in coverage for message in row["warnings"])
    limitations = [
        "四条规则与参数固定：训练段只作参考对照，没有调参、机器学习或自动启用。",
        "股票池是运行时的持仓与已清仓列表，不是历史时点选股；结论不能推广到全市场。",
        "每折及留出段从同额现金、空仓开始，不共享持仓或现金；分段收益不是连续实盘资金曲线。",
        "历史日线、股票池与资金分配在本次运行中冻结；所有后续验证和压力测试使用同一数据版本。",
        "最终留出不进入任何前面折；反复查看留出后再改规则会破坏独立性，应另留新数据验证。",
        "复权由现有行情源决定，未建立分红与拆股公司行动流水，不能保证ETF含息总回报。",
        "日线与成交量限制不能精确模拟盘口、涨跌停、开盘流动性或真实分钟成交；费用需按券商校准。",
        "税费使用当前统一假设而非历史逐日税率；港股整手及费用尚未单独校准。",
        "无风险收益为用户指定的同币种年化参考，默认0%，不是自动读取的3个月美债历史利率。",
        "样本门槛与研究检查不是统计显著性检验，不保证未来收益，不会修改账本或实际交易。",
    ]
    return {
        "engine": "AKQuant",
        "market": market,
        "currency": MARKET_CURRENCIES.get(market, "USD"),
        "mode": "fixed_rules_walk_forward",
        "start": snapshot.start,
        "end": snapshot.end,
        "data_version": snapshot.data_version,
        "settings": {
            "train_sessions": settings.train_sessions,
            "test_sessions": settings.test_sessions,
            "holdout_sessions": settings.holdout_sessions,
            "min_closed_cycles": settings.min_closed_cycles,
            "min_fold_cycles": MIN_FOLD_CYCLES,
            "min_holdout_cycles": MIN_HOLDOUT_CYCLES,
            "risk_free_rate_pct": settings.risk_free_rate_pct,
            "execution": "next_open",
            "warmup_bars": WARMUP_BARS,
            "max_folds": MAX_FOLDS,
        },
        "note": "按交易日滚动向前验证固定规则，参考训练段不挑参数；验证段互不重叠，最终留出单独评价。正常与双倍滑点均和同股票池、同撮合费用的买入不动比较。",
        "warnings": list(dict.fromkeys(warnings)),
        "limitations": limitations,
        "coverage": coverage,
        "folds": folds,
        "holdout": holdout,
        "summary": assessment(folds, holdout, coverage, settings),
    }
