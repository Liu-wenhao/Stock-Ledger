from datetime import date

from app.services.backtest_quality import BacktestSnapshot, session_days


def make_bars(count=625, market="us"):
    days = session_days(market, date(2023, 1, 1), date(2026, 11, 20))[:count]
    return [{"d": day, "o": 10.0, "h": 11.0, "l": 9.0, "c": 10.0, "v": 1_000_000.0} for day in days]


def make_snapshot(count=625, market="us", symbols=("NASDAQ:INTC",)):
    bars = make_bars(count, market)
    total = 300_000.0 if market == "cn" else 30_000.0
    stake = total * 0.8 / len(symbols)
    return BacktestSnapshot(
        market=market, symbols=tuple(symbols), names={},
        histories={symbol: [dict(bar) for bar in bars] for symbol in symbols},
        errors={}, invalid_counts={}, source_warnings={},
        sleeves=tuple("even" for symbol in symbols), stakes=tuple(stake for symbol in symbols),
        total=total, idle=total * 0.2,
        start=date.fromisoformat(bars[120]["d"]), end=date.fromisoformat(bars[-1]["d"]),
        requested_start=None, requested_end=None, data_version="synthetic-fixed-data", index_bars=[],
    )


def make_metrics(cycles=8, excess=2.0, drawdown=5.0, complete=True):
    return {
        "complete": complete, "return_pct": 10.0 + excess, "baseline_return_pct": 10.0,
        "excess_return_pct": excess, "max_drawdown_pct": drawdown,
        "baseline_drawdown_pct": 8.0, "sharpe": 1.0, "calmar": 1.0,
        "closed_cycles": cycles, "closed_trades": cycles, "fees": 3.0,
        "rule_stats": [], "warnings": [],
    }
