from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field


class PortfolioSummary(BaseModel):
    portfolio_value: Decimal
    holdings_value: Decimal = Decimal("0")
    bond_value: Decimal = Decimal("0")
    bond_pnl: Decimal = Decimal("0")
    cash: Decimal
    unrealized_pnl: Decimal
    unrealized_pnl_percent: Decimal
    day_change: Decimal
    day_change_percent: Decimal
    realized_pnl: Decimal
    realized_pnl_percent: Decimal = Decimal("0")
    dividends: Decimal
    commissions: Decimal = Decimal("0")
    total_pnl: Decimal
    total_pnl_percent: Decimal
    annualized_return: Decimal
    currency: str = "USD"
    as_of: datetime


class HoldingRow(BaseModel):
    symbol: str
    name: str | None = None
    asset_class: Literal["stock", "bond"] = "stock"
    logo_url: str | None = None
    exchange: str | None = None
    currency: str | None = None
    quantity: Decimal
    # Break-even basis: includes this cycle's realized P/L, so that
    # (last_price - avg_price) * quantity == total_pnl
    avg_price: Decimal
    last_price: Decimal | None = None
    # Strategy stop levels for the open lot: ATR chandelier and cost minus 2x entry-day ATR.
    suggested_stop_price: Decimal | None = None
    mandatory_stop_price: Decimal | None = None
    # User-set stop on the holdings page; quantity is how many shares to sell.
    stop_price: Decimal | None = None
    stop_qty: Decimal | None = None
    take_profit_price: Decimal | None = None
    # Planned position: share count and/or max cash still in this name.
    target_qty: Decimal | None = None
    max_buy_amount: Decimal | None = None
    # US market quote/bar time for last_price / 价格; omit/null when unknown
    price_as_of: datetime | None = None
    cost_basis: Decimal
    # Raw moving-average cost of the open lot (money actually still in it),
    # before realized P/L is folded in. Used for 投资总额.
    lot_avg_price: Decimal = Decimal("0")
    lot_cost_basis: Decimal = Decimal("0")
    market_value: Decimal
    invested: Decimal = Decimal("0")
    allocation: Decimal
    total_pnl: Decimal
    total_pnl_percent: Decimal
    day_change: Decimal | None = None
    day_change_percent: Decimal | None = None
    open_price: Decimal | None = None
    high_price: Decimal | None = None
    low_price: Decimal | None = None
    prev_close: Decimal | None = None
    closed: bool = False
    dividends: Decimal = Decimal("0")
    realized_pnl: Decimal = Decimal("0")
    trade_count: int = 0
    cycle_started_at: datetime | None = None
    closed_cycles_pnl: Decimal = Decimal("0")


class ClosedCycleRow(BaseModel):
    cycle_index: int
    started_at: datetime | None = None
    ended_at: datetime | None = None
    trade_count: int = 0
    realized_cost: Decimal = Decimal("0")
    realized_pnl: Decimal = Decimal("0")
    realized_pnl_percent: Decimal = Decimal("0")
    buy_amount: Decimal = Decimal("0")
    sell_amount: Decimal = Decimal("0")
    # Weighted average buy price over the cycle: buy_amount / buy_quantity
    avg_price: Decimal = Decimal("0")


class ClosedHoldingRow(BaseModel):
    symbol: str
    name: str | None = None
    logo_url: str | None = None
    exchange: str | None = None
    cycle_count: int = 0
    trade_count: int = 0
    realized_cost: Decimal = Decimal("0")
    realized_pnl: Decimal = Decimal("0")
    realized_pnl_percent: Decimal = Decimal("0")
    buy_amount: Decimal = Decimal("0")
    sell_amount: Decimal = Decimal("0")
    # Weighted average buy price across all closed cycles of this symbol
    avg_price: Decimal = Decimal("0")
    currently_open: bool = False
    # Named cycles (not children) so ant-design-vue won't treat rows as tree data
    cycles: list[ClosedCycleRow] = Field(default_factory=list)


class HoldingsResponse(BaseModel):
    items: list[HoldingRow]
    total_market_value: Decimal
    cash: Decimal


class PositionStopUpdate(BaseModel):
    symbol: str
    stop_price: Decimal | None = None
    stop_qty: Decimal | None = None
    take_profit_price: Decimal | None = None


class PositionLimitUpdate(BaseModel):
    symbol: str
    target_qty: Decimal | None = None
    max_buy_amount: Decimal | None = None


class PositionAssetClassUpdate(BaseModel):
    symbol: str
    asset_class: Literal["stock", "bond"]


class PositionAssetClassOut(BaseModel):
    symbol: str
    asset_class: Literal["stock", "bond"]


class PositionSleeveUpdate(BaseModel):
    symbol: str
    sleeve: Literal["core", "satellite"]


class PositionSleeveOut(BaseModel):
    symbol: str
    sleeve: str


class PositionStopOut(BaseModel):
    symbol: str
    stop_price: Decimal | None = None
    stop_qty: Decimal | None = None
    take_profit_price: Decimal | None = None
    target_qty: Decimal | None = None
    max_buy_amount: Decimal | None = None


class ClosedHoldingsResponse(BaseModel):
    items: list[ClosedHoldingRow]
    total_trade_count: int = 0
    total_realized_pnl: Decimal = Decimal("0")
    total_realized_cost: Decimal = Decimal("0")
    total_buy_amount: Decimal = Decimal("0")
    total_sell_amount: Decimal = Decimal("0")
    total_market_value: Decimal = Decimal("0")
    cash: Decimal = Decimal("0")


class CumulativeCycleRow(BaseModel):
    cycle_index: int
    status: str
    started_at: datetime | None = None
    ended_at: datetime | None = None
    trade_count: int = 0
    avg_price: Decimal = Decimal("0")
    price: Decimal | None = None
    cost: Decimal = Decimal("0")
    pnl: Decimal = Decimal("0")
    pnl_percent: Decimal = Decimal("0")


class CumulativeHoldingRow(BaseModel):
    symbol: str
    name: str | None = None
    logo_url: str | None = None
    exchange: str | None = None
    cycle_count: int = 0
    trade_count: int = 0
    avg_price: Decimal = Decimal("0")
    last_price: Decimal | None = None
    price_as_of: datetime | None = None
    cost: Decimal = Decimal("0")
    total_pnl: Decimal = Decimal("0")
    # None when the diluted cost basis is <= 0 (nothing left at risk)
    total_pnl_percent: Decimal | None = None
    cycles: list[CumulativeCycleRow] = Field(default_factory=list)


class CumulativeHoldingsResponse(BaseModel):
    items: list[CumulativeHoldingRow]
    total_trade_count: int = 0
    total_cost: Decimal = Decimal("0")
    total_pnl: Decimal = Decimal("0")
    total_pnl_percent: Decimal = Decimal("0")
    total_market_value: Decimal = Decimal("0")
    cash: Decimal = Decimal("0")


class NavPoint(BaseModel):
    date: date
    total_value: Decimal
    cash: Decimal = Decimal("0")
    holdings_value: Decimal = Decimal("0")
    realized_pnl: Decimal
    total_pnl: Decimal
    return_percent: Decimal | None = None
    holdings_percent: Decimal | None = None
    cash_percent: Decimal | None = None


class RangeStat(BaseModel):
    key: str
    label: str
    return_percent: Decimal | None = None
    holdings_return_percent: Decimal | None = None
    cash_return_percent: Decimal | None = None
    pnl: Decimal | None = None
    holdings_pnl: Decimal | None = None
    cash_pnl: Decimal | None = None


class NavSeriesResponse(BaseModel):
    mode: str
    points: list[NavPoint]
    ranges: list[RangeStat]


class MoverItem(BaseModel):
    symbol: str
    name: str | None = None
    logo_url: str | None = None
    change: Decimal = Decimal("0")
    change_percent: Decimal
    closed: bool = False


class DailyMoversResponse(BaseModel):
    winners: list[MoverItem]
    losers: list[MoverItem]


class PeriodPerformanceSection(BaseModel):
    pnl: Decimal = Decimal("0")
    pnl_percent: Decimal = Decimal("0")
    winners: list[MoverItem] = Field(default_factory=list)
    losers: list[MoverItem] = Field(default_factory=list)


class PeriodPerformanceResponse(BaseModel):
    range: str
    holding: PeriodPerformanceSection
    closed: PeriodPerformanceSection
    cumulative: PeriodPerformanceSection


class MonthlyReturnPoint(BaseModel):
    month: str
    month_key: str | None = None
    start_date: date | None = None
    end_date: date | None = None
    portfolio_percent: Decimal
    benchmark_percent: Decimal | None = None


class MonthlyReturnsResponse(BaseModel):
    items: list[MonthlyReturnPoint]
    benchmark: str = "QQQ"


class ProfitSeriesResponse(BaseModel):
    points: list[NavPoint]
    ranges: list[RangeStat]


class BenchmarkReturnPoint(BaseModel):
    date: date
    return_percent: Decimal | None = None
    quote_date: date | None = None


class BenchmarkReturnSeries(BaseModel):
    key: str
    label: str
    source: str
    note: str
    status: Literal["ok", "partial", "unavailable"]
    as_of: date | None = None
    return_percent: Decimal | None = None
    annualized_yield: Decimal | None = None
    points: list[BenchmarkReturnPoint] = Field(default_factory=list)


class BenchmarkComparisonResponse(BaseModel):
    start_date: date
    end_date: date | None = None
    currency: str = "USD"
    dates: list[date] = Field(default_factory=list)
    series: list[BenchmarkReturnSeries] = Field(default_factory=list)
    note: str


class DailyPnlItem(BaseModel):
    date: date
    pnl: Decimal
    pnl_percent: Decimal = Decimal("0")


class DailyPnlSummary(BaseModel):
    total_pnl: Decimal = Decimal("0")
    profit_days: int = 0
    loss_days: int = 0
    flat_days: int = 0
    best_day_pnl: Decimal | None = None
    worst_day_pnl: Decimal | None = None


class DailyPnlCalendarResponse(BaseModel):
    granularity: str = "day"
    year: int
    month: int | None = None
    years: list[int]
    months: list[int] = Field(default_factory=list)
    items: list[DailyPnlItem]
    summary: DailyPnlSummary


class DailyHoldingPnlRow(BaseModel):
    symbol: str
    name: str | None = None
    logo_url: str | None = None
    exchange: str | None = None
    opening_quantity: Decimal = Decimal("0")
    quantity: Decimal = Decimal("0")
    prev_close: Decimal | None = None
    close_price: Decimal | None = None
    buy_amount: Decimal = Decimal("0")
    sell_amount: Decimal = Decimal("0")
    commission: Decimal = Decimal("0")
    gross_pnl: Decimal | None = None
    gross_pnl_percent: Decimal | None = None
    day_pnl: Decimal | None = None
    day_pnl_percent: Decimal | None = None
    status: str
    trade_count: int = 0
    pricing_complete: bool = False


class DailyHoldingsPnlResponse(BaseModel):
    date: date
    start_date: date | None = None
    end_date: date | None = None
    total_gross_pnl: Decimal = Decimal("0")
    total_commission: Decimal = Decimal("0")
    total_pnl: Decimal = Decimal("0")
    items: list[DailyHoldingPnlRow] = Field(default_factory=list)


class QuoteOut(BaseModel):
    symbol: str
    price: Decimal | None = None
    change_percent: Decimal | None = None
    name: str | None = None


class SymbolSearchItem(BaseModel):
    symbol: str
    name: str | None = None
    logo_url: str | None = None


class ReviewMeta(BaseModel):
    trades: int = 0
    symbols: int = 0
    first_trade_at: datetime | None = None
    last_trade_at: datetime | None = None
    start_date: date | None = None
    end_date: date | None = None


class ReviewCapital(BaseModel):
    deposits: Decimal = Decimal("0")
    buy_notional: Decimal = Decimal("0")
    sell_notional: Decimal = Decimal("0")
    turnover_x: Decimal = Decimal("0")
    commissions: Decimal = Decimal("0")
    realized: Decimal = Decimal("0")
    realized_pct: Decimal = Decimal("0")
    closed_pnl: Decimal = Decimal("0")
    holding_pnl: Decimal = Decimal("0")


class ReviewBehavior(BaseModel):
    closed_cycles: int = 0
    wins: int = 0
    losses: int = 0
    win_rate: Decimal = Decimal("0")
    avg_win: Decimal = Decimal("0")
    avg_loss: Decimal = Decimal("0")
    payoff: Decimal = Decimal("0")
    profit_factor: Decimal = Decimal("0")
    avg_win_days: Decimal = Decimal("0")
    avg_loss_days: Decimal = Decimal("0")
    addon_below_avg: int = 0
    same_day_flips: int = 0
    t_trades: int = 0
    t_wins: int = 0
    t_losses: int = 0
    t_win_rate: Decimal = Decimal("0")
    t_pnl: Decimal = Decimal("0")


class ReviewSymbolRow(BaseModel):
    symbol: str
    realized: Decimal = Decimal("0")
    cost: Decimal = Decimal("0")
    return_pct: Decimal = Decimal("0")
    cycles: int = 0
    trades: int = 0
    avg_holding_days: Decimal = Decimal("0")
    addon_below_avg: int = 0
    status: str = ""


class ReviewMonthRow(BaseModel):
    month: str
    trades: int = 0
    realized: Decimal = Decimal("0")
    wins: int = 0
    losses: int = 0


class ReviewCycleRow(BaseModel):
    symbol: str
    started_at: datetime
    ended_at: datetime
    holding_days: int = 0
    realized: Decimal = Decimal("0")
    cost: Decimal = Decimal("0")
    return_pct: Decimal = Decimal("0")
    trades: int = 0
    addon_below_avg: int = 0


class ReviewOpenPosition(BaseModel):
    symbol: str
    qty: Decimal = Decimal("0")
    avg_price: Decimal = Decimal("0")
    cost: Decimal = Decimal("0")
    realized_pnl: Decimal = Decimal("0")
    cycle_started_at: datetime | None = None


class ReviewResponse(BaseModel):
    warnings: list[str] = Field(default_factory=list)
    meta: ReviewMeta
    capital: ReviewCapital
    behavior: ReviewBehavior
    symbols: list[ReviewSymbolRow] = Field(default_factory=list)
    monthly: list[ReviewMonthRow] = Field(default_factory=list)
    cycles: list[ReviewCycleRow] = Field(default_factory=list)
    open_positions: list[ReviewOpenPosition] = Field(default_factory=list)


class StrategyOpenPosition(ReviewOpenPosition):
    current_price: Decimal | None = None
    market_value: Decimal | None = None
    # Open-lot P/L remains available for stop-sensitive displays.
    pnl: Decimal | None = None
    pnl_pct: Decimal | None = None
    # Current cycle total P/L, matching the holdings page's cumulative P/L.
    total_pnl: Decimal | None = None
    total_pnl_percent: Decimal | None = None
    holding_days: int = 0
    time_stop_due: bool = False
    hard_stop_price: Decimal | None = None
    trailing_stop_price: Decimal | None = None
    high_water_price: Decimal | None = None
    stop_price: Decimal | None = None
    stop_source: str = "硬止损"
    action: str = "hold"
    action_tone: str = "hold"
    action_label: str = ""
    action_note: str = ""


class ReentryCandidate(BaseModel):
    symbol: str
    exited_at: datetime
    sessions_since_exit: int = 0
    sessions_estimated: bool = False
    cooldown_sessions: int = 5
    cooldown_met: bool = False
    cooldown_remaining: int = 5
    current_price: Decimal | None = None
    exit_price: Decimal | None = None
    change_since_exit_pct: Decimal | None = None
    ma10: Decimal | None = None
    previous_20_high: Decimal | None = None
    stabilized: bool = False
    breakout: bool = False
    technical_signal: str = ""
    technical_ready: bool = False
    prior_realized: Decimal = Decimal("0")
    prior_return_pct: Decimal = Decimal("0")
    status: str = "watching"
    status_label: str = ""
    status_note: str = ""


class AdviceSignal(BaseModel):
    """A buy rule whose checks all pass on the current session bar."""

    id: str
    name: str
    detail: str = ""
    exit: str = ""
    exit_now: str = ""


class AdviceMetrics(BaseModel):
    illiq: float | None = None
    illiq_date: str | None = None
    volume: float | None = None
    turnover: float | None = None
    anchor_date: str | None = None
    anchor_vwap: float | None = None
    vs_anchor: float | None = None
    ma20: float | None = None
    ma5: float | None = None
    ma10: float | None = None
    ma_order: str | None = None
    bandwidth: float | None = None
    vol: float | None = None
    mom: float | None = None
    vol_cap: float | None = None
    rp_weight: float | None = None
    pe: float | None = None
    erp: float | None = None
    signals: list[AdviceSignal] = Field(default_factory=list)


class TrendSection(BaseModel):
    title: str
    trend: str
    advice: str


class AdviceItem(BaseModel):
    symbol: str
    ticker: str
    name: str | None = None
    last: float | None = None
    stage: str
    tone: str = "neutral"
    headline: str = ""
    sections: list[TrendSection] = Field(default_factory=list)
    stop_price: float | None = None
    stop_hit: bool = False
    lines: list[str] = Field(default_factory=list)
    metrics: AdviceMetrics = Field(default_factory=AdviceMetrics)


class HoldingsAdvice(BaseModel):
    as_of: str | None = None
    us10y: float | None = None
    target_vol: float = 0.20
    headline: str
    points: list[str] = Field(default_factory=list)
    account_vol: float | None = None
    book_vol: float | None = None
    equity_weight: float | None = None
    equity_cap: float | None = None
    cash_weight: float | None = None
    items: list[AdviceItem] = Field(default_factory=list)


class SignalCheck(BaseModel):
    label: str
    ok: bool = False


class StrategySignal(BaseModel):
    id: str
    name: str
    ready: bool = False
    detail: str = ""
    exit: str = ""
    exit_now: str = ""
    need: int = 0
    opt_hits: int = 0
    core: list[SignalCheck] = Field(default_factory=list)
    optional: list[SignalCheck] = Field(default_factory=list)


class AdviceMark(BaseModel):
    side: str
    # "position": the walked position's buy or exit. "rule": a sell rule turned ready.
    kind: str = "position"
    rule: str = ""
    reason: str = ""


class IndicatorTrade(BaseModel):
    id: int
    side: Literal["Buy", "Sell", "Dividend", "Bonus"]
    qty: float
    fill_price: float
    commission: float = 0
    closing_time: datetime
    notes: str | None = None


class IndicatorPoint(BaseModel):
    date: str
    open: float | None = None
    high: float | None = None
    low: float | None = None
    close: float | None = None
    prev_close: float | None = None
    day_change: float | None = None
    day_change_percent: float | None = None
    volume: float | None = None
    turnover: float | None = None
    illiq: float | None = None
    ma5: float | None = None
    ma10: float | None = None
    ma20: float | None = None
    boll_upper: float | None = None
    boll_lower: float | None = None
    macd_dif: float | None = None
    macd_dea: float | None = None
    macd: float | None = None
    ma_order: str | None = None
    vs_ma20: float | None = None
    anchor_date: str | None = None
    anchor_vwap: float | None = None
    vs_anchor: float | None = None
    bandwidth: float | None = None
    vol: float | None = None
    vol_cap: float | None = None
    mom: float | None = None
    signal: str | None = None
    vol_squeeze: bool = False
    rsi: float | None = None
    stop_candle: str | None = None
    drawdown_pct: float | None = None
    rebound_pct: float | None = None
    swing_high_date: str | None = None
    swing_low_date: str | None = None
    strategies: list[StrategySignal] = Field(default_factory=list)
    sells: list[StrategySignal] = Field(default_factory=list)
    advice: list[AdviceMark] = Field(default_factory=list)
    trades: list[IndicatorTrade] = Field(default_factory=list)
    position_qty: float = 0
    position_avg_cost: float | None = None


class TrendBrief(BaseModel):
    headline: str
    sections: list[TrendSection] = Field(default_factory=list)
    stop_price: float | None = None
    stop_hit: bool = False
    target_price: float | None = None
    level_note: str = ""


class IndicatorHistory(BaseModel):
    symbol: str
    ticker: str
    since: str | None = None
    before: str | None = None
    has_more: bool = False
    history_pending: bool = False
    history_note: str = ""
    points: list[IndicatorPoint] = Field(default_factory=list)
    brief: TrendBrief | None = None


class SentimentBreadth(BaseModel):
    key: str = ""
    pair: str = ""
    session_date: str | None = None
    phase: str = ""
    universe: str
    count: int = 0
    advancers: int = 0
    decliners: int = 0
    unchanged: int = 0
    up_ratio: float | None = None
    arms: float | None = None
    median_change: float | None = None
    strong_up: int | None = None
    strong_down: int | None = None
    above_ma20: float | None = None
    ma_valid: int | None = None
    ma_total: int | None = None
    ma_pending: bool = False
    # Full-A card carries CSI 300 here for the side-by-side Arms panel.
    narrow_key: str = ""
    narrow: "SentimentBreadth | None" = None


class SentimentSeriesPoint(BaseModel):
    date: str
    close: float


class SentimentVix(BaseModel):
    last: float | None = None
    day_change: float | None = None
    ma20: float | None = None
    vs_ma20: float | None = None
    history: list[SentimentSeriesPoint] = Field(default_factory=list)


class SentimentIndex(BaseModel):
    name: str
    last: float | None = None
    day_change: float | None = None
    ret_5d: float | None = None
    ma20: float | None = None
    vs_ma20: float | None = None
    history: list[SentimentSeriesPoint] = Field(default_factory=list)


class MarketSentiment(BaseModel):
    as_of: str | None = None
    label: str
    tone: str = "info"
    note: str
    breadth: SentimentBreadth | None = None
    books: list[SentimentBreadth] = Field(default_factory=list)
    vix: SentimentVix | None = None
    indexes: list[SentimentIndex] = Field(default_factory=list)
    arms_index: SentimentIndex | None = None


class BreadthHistoryPoint(BaseModel):
    date: str
    phase: str = "pm"
    advancers: int = 0
    decliners: int = 0
    unchanged: int = 0
    up_ratio: float | None = None
    breadth: float | None = None
    arms: float | None = None
    above_ma20: float | None = None


class BreadthSignalCell(BaseModel):
    n: int
    mean: float
    win: float


class BreadthSignalRule(BaseModel):
    id: str
    label: str
    condition: str
    days: int
    episodes: int
    stats: dict[str, BreadthSignalCell | None] = Field(default_factory=dict)
    tone: str
    verdict: str
    stable: bool | None = None


class BreadthSignalStudy(BaseModel):
    index_name: str
    start: str
    end: str
    days: int
    horizons: list[int] = Field(default_factory=list)
    baseline: dict[str, BreadthSignalCell | None] = Field(default_factory=dict)
    rules: list[BreadthSignalRule] = Field(default_factory=list)


class BreadthHistory(BaseModel):
    book: str = ""
    universe: str
    basis: str
    note: str = ""
    points: list[BreadthHistoryPoint] = Field(default_factory=list)
    signals: BreadthSignalStudy | None = None


class CnActivityBucket(BaseModel):
    label: str
    count: int


class CnActivity(BaseModel):
    date: str | None = None
    up: int | None = None
    down: int | None = None
    limit_up: int | None = None
    limit_down: int | None = None
    buckets: list[CnActivityBucket] = Field(default_factory=list)


class CnSseDeal(BaseModel):
    date: str | None = None
    amount: float | None = None
    volume: float | None = None
    pe: float | None = None
    turnover: float | None = None


class CnFundFlow(BaseModel):
    date: str | None = None
    main: float | None = None
    main_ratio: float | None = None
    super_order: float | None = None
    super_ratio: float | None = None
    large: float | None = None
    large_ratio: float | None = None
    mid: float | None = None
    mid_ratio: float | None = None
    small: float | None = None
    small_ratio: float | None = None


class CnNorthbound(BaseModel):
    board: str
    net_buy: float | None = None
    inflow: float | None = None
    up: int | None = None
    down: int | None = None
    index_name: str | None = None
    index_change: float | None = None


class CnFlowEtf(BaseModel):
    code: str
    name: str
    shares: float | None = None
    change_pct: float | None = None


class CnFlowSnapshot(BaseModel):
    """A-share margin balance and broad-ETF share changes. Descriptive only."""

    margin_date: str | None = None
    margin_balance: float | None = None
    margin_ratio: float | None = None
    margin_change_pct: float | None = None
    margin_rank: float | None = None
    etf_date: str | None = None
    etf_base_date: str | None = None
    etfs: list[CnFlowEtf] = Field(default_factory=list)
    note: str = ""


class CnMarketDesk(BaseModel):
    activity: CnActivity = Field(default_factory=CnActivity)
    sse: CnSseDeal = Field(default_factory=CnSseDeal)
    flow: CnFundFlow = Field(default_factory=CnFundFlow)
    north: list[CnNorthbound] = Field(default_factory=list)


class CnStockFlow(BaseModel):
    symbol: str
    main: float | None = None
    main_ratio: float | None = None
    buy_volume: float | None = None
    sell_volume: float | None = None
    neutral_volume: float | None = None


class CnStockFlowBook(BaseModel):
    items: list[CnStockFlow] = Field(default_factory=list)


class AllocationSleeve(BaseModel):
    key: str
    label: str
    target_pct: float
    target_amount: Decimal = Decimal("0")
    current_pct: float = 0
    current_amount: Decimal = Decimal("0")
    gap: Decimal = Decimal("0")


class AllocationName(BaseModel):
    symbol: str
    ticker: str
    sleeve: str
    sleeve_key: str = "satellite"
    market_value: Decimal = Decimal("0")
    weight: float = 0
    room: Decimal = Decimal("0")


class StrategyAllocation(BaseModel):
    equity: Decimal = Decimal("0")
    cash: Decimal = Decimal("0")
    holdings_value: Decimal = Decimal("0")
    single_cap: Decimal = Decimal("0")
    core_single_cap: Decimal = Decimal("0")
    core_count: int = 0
    satellite_count: int = 0
    core_max: int = 3
    satellite_max: int = 5
    tranche: Decimal = Decimal("0")
    sleeves: list[AllocationSleeve] = Field(default_factory=list)
    names: list[AllocationName] = Field(default_factory=list)
    note: str = ""


class StrategyRule(BaseModel):
    id: str
    name: str
    kind: str = "trend"
    sizing: str = ""
    core: list[str] = Field(default_factory=list)
    optional: list[str] = Field(default_factory=list)
    need: int = 0
    stop_atr: float = 0
    exit_steps: list[str] = Field(default_factory=list)


class StrategyEngineResponse(BaseModel):
    engine_code: str = ""


class StrategyResponse(ReviewResponse):
    open_positions: list[StrategyOpenPosition] = Field(default_factory=list)
    reentry_candidates: list[ReentryCandidate] = Field(default_factory=list)
    reentry_screened: int = 0
    allocation: StrategyAllocation | None = None
    rules: list[StrategyRule] = Field(default_factory=list)


class BacktestSignalCondition(BaseModel):
    label: str
    ok: bool = False


class BacktestSignalRule(BaseModel):
    name: str
    ready: bool = False
    need: int = 0
    opt_hits: int = 0
    core: list[BacktestSignalCondition] = Field(default_factory=list)
    optional: list[BacktestSignalCondition] = Field(default_factory=list)


class BacktestTrade(BaseModel):
    symbol: str
    entry: str
    exit: str = ""
    entry_at: str = ""
    exit_at: str = ""
    entry_price: float | None = None
    exit_price: float | None = None
    qty: float | None = None
    commission: float | None = None
    pnl: float | None = None
    signal: str = ""
    exit_signal: str = ""
    rule: str = ""
    exit_rule: str = ""
    return_pct: float | None = None
    held: int = 0
    rsi: float | None = None
    mom: float | None = None
    ma20: float | None = None
    vs_ma20: float | None = None
    arms: float | None = None
    above_ma20: float | None = None
    advancers: int | None = None
    decliners: int | None = None
    signal_rules: list[BacktestSignalRule] = Field(default_factory=list)


class BacktestSymbol(BaseModel):
    symbol: str
    name: str | None = None
    bars: int = 0
    return_pct: float | None = None
    max_drawdown_pct: float | None = None
    closed_trades: int = 0
    win_rate: float | None = None
    end_value: float | None = None
    total_fees: float | None = None
    cash: float = 0
    sleeve: str = ""
    pnl: float | None = None
    rule: str = ""
    error: str = ""
    trades: list[BacktestTrade] = Field(default_factory=list)


class BacktestRuleCheck(BaseModel):
    """One rule's verdict on a single bar. Labels come from the rule catalog, in order."""

    ready: bool = False
    core: list[bool] = Field(default_factory=list)
    opt: list[bool] = Field(default_factory=list)


class BacktestCandle(BaseModel):
    d: str
    o: float
    h: float
    l: float
    c: float
    v: float = 0
    checks: list[BacktestRuleCheck] = Field(default_factory=list)
    sells: list[BacktestSignalRule] = Field(default_factory=list)


class BacktestCandlesResponse(BaseModel):
    symbol: str
    name: str | None = None
    candles: list[BacktestCandle] = Field(default_factory=list)


class BacktestCompareRow(BaseModel):
    """Net comparison using the requested same-currency risk-free reference."""

    label: str
    note: str = ""
    end_value: float | None = None
    pnl: float | None = None
    return_pct: float | None = None
    annual_pct: float | None = None
    sharpe: float | None = None
    max_drawdown_pct: float | None = None
    calmar: float | None = None


class BacktestRuleStat(BaseModel):
    """Closed rounds led by one rule. expect_r averages every closed lot's result in units of 1R."""

    rule: str
    cycles: int = 0
    lots: int = 0
    win_rate: float | None = None
    payoff: float | None = None
    expect_r: float | None = None
    held: float | None = None
    gross: float = 0
    commission: float = 0
    net: float = 0


class BacktestExcursion(BaseModel):
    """How far price moved against (MAE) and for (MFE) the first entry, in units of 1R."""

    rule: str
    stop_atr: float | None = None
    cycles: int = 0
    wins: int = 0
    win_mae_p50: float | None = None
    win_mae_p75: float | None = None
    win_mae_max: float | None = None
    loss_mfe_p50: float | None = None
    touched: int = 0
    touched_won: int = 0
    reach_15: float | None = None
    reach_25: float | None = None


class BacktestCost(BaseModel):
    trades: int = 0
    gross: float = 0
    commission: float = 0
    net: float = 0
    share_pct: float | None = None
    total_fees: float | None = None


class BacktestCoverage(BaseModel):
    symbol: str
    name: str | None = None
    source: str
    available_start: date | None = None
    available_end: date | None = None
    bars: int = 0
    window_bars: int = 0
    warmup_bars: int = 0
    missing_sessions: int = 0
    invalid_bars: int = 0
    complete: bool = False
    error: str = ""
    warnings: list[str] = Field(default_factory=list)


class BacktestResponse(BaseModel):
    engine: str = "AKQuant"
    market: str
    currency: str = "USD"
    execution: Literal["next_open", "current_close"] = "current_close"
    risk_free_rate_pct: float = 0
    slippage_multiplier: float = 1
    warmup_bars: int = 120
    data_version: str = ""
    complete: bool = False
    closed_cycles: int = 0
    requested_start: date | None = None
    requested_end: date | None = None
    coverage: list[BacktestCoverage] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    profile: str = ""
    cash: float = 30000
    idle_cash: float = 0
    end_value: float | None = None
    pnl: float | None = None
    return_pct: float | None = None
    start: date | None = None
    end: date | None = None
    note: str = ""
    compare: list[BacktestCompareRow] = Field(default_factory=list)
    rule_stats: list[BacktestRuleStat] = Field(default_factory=list)
    excursions: list[BacktestExcursion] = Field(default_factory=list)
    cost: BacktestCost | None = None
    items: list[BacktestSymbol] = Field(default_factory=list)


class BacktestValidationSettings(BaseModel):
    train_sessions: int = 252
    test_sessions: int = 63
    holdout_sessions: int = 63
    min_closed_cycles: int = 20
    min_fold_cycles: int = 5
    min_holdout_cycles: int = 5
    risk_free_rate_pct: float = 0
    execution: Literal["next_open"] = "next_open"
    warmup_bars: int = 120
    max_folds: int = 16


class BacktestValidationMetrics(BaseModel):
    complete: bool = False
    return_pct: float | None = None
    baseline_return_pct: float | None = None
    excess_return_pct: float | None = None
    max_drawdown_pct: float | None = None
    baseline_drawdown_pct: float | None = None
    sharpe: float | None = None
    calmar: float | None = None
    closed_cycles: int = 0
    closed_trades: int = 0
    fees: float | None = None
    rule_stats: list[BacktestRuleStat] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class BacktestValidationFold(BaseModel):
    index: int
    train_start: date
    train_end: date
    test_start: date
    test_end: date
    training: BacktestValidationMetrics
    test: BacktestValidationMetrics
    stress: BacktestValidationMetrics


class BacktestValidationHoldout(BaseModel):
    start: date
    end: date
    test: BacktestValidationMetrics
    stress: BacktestValidationMetrics


class BacktestValidationSummary(BaseModel):
    status: Literal["insufficient", "needs_review", "consistent"] = "insufficient"
    reasons: list[str] = Field(default_factory=list)
    total_folds: int = 0
    positive_folds: int = 0
    positive_ratio_pct: float | None = None
    validation_cycles: int = 0
    median_excess_pct: float | None = None
    worst_drawdown_pct: float | None = None


class BacktestValidationResponse(BaseModel):
    engine: str = "AKQuant"
    market: str
    currency: str
    mode: Literal["fixed_rules_walk_forward"] = "fixed_rules_walk_forward"
    start: date | None = None
    end: date | None = None
    data_version: str
    settings: BacktestValidationSettings
    note: str = ""
    warnings: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    coverage: list[BacktestCoverage] = Field(default_factory=list)
    folds: list[BacktestValidationFold] = Field(default_factory=list)
    holdout: BacktestValidationHoldout | None = None
    summary: BacktestValidationSummary


class BacktestSymbolOption(BaseModel):
    symbol: str
    name: str = ""
    held: bool = True


class BacktestSymbolsResponse(BaseModel):
    market: str
    items: list[BacktestSymbolOption] = Field(default_factory=list)
