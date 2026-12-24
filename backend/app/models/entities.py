from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import BigInteger, Date, DateTime, ForeignKey, Index, LargeBinary, Numeric, PrimaryKeyConstraint, String, Text, UniqueConstraint, func
from sqlalchemy.dialects.mysql import MEDIUMBLOB, MEDIUMTEXT
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base


class AuthUser(Base):
    __tablename__ = "auth_user"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    username: Mapped[str] = mapped_column(String(64), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class AuthSession(Base):
    __tablename__ = "auth_session"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("auth_user.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, index=True)


class Portfolio(Base):
    __tablename__ = "portfolio"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    base_currency: Mapped[str] = mapped_column(String(16), nullable=False, default="USD")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    trades: Mapped[list["Trade"]] = relationship(back_populates="portfolio")


class Trade(Base):
    __tablename__ = "trade"
    __table_args__ = (Index("ix_trade_portfolio_time", "portfolio_id", "closing_time"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    portfolio_id: Mapped[int] = mapped_column(ForeignKey("portfolio.id"), nullable=False, default=1)
    symbol: Mapped[str | None] = mapped_column(String(64), nullable=True)
    side: Mapped[str] = mapped_column(String(32), nullable=False)
    qty: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False, default=0)
    fill_price: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False, default=0)
    commission: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False, default=0)
    closing_time: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    notes: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )

    portfolio: Mapped["Portfolio"] = relationship(back_populates="trades")


class SymbolMeta(Base):
    __tablename__ = "symbol_meta"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    symbol: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    yahoo_symbol: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    exchange: Mapped[str | None] = mapped_column(String(64), nullable=True)
    currency: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # stock unless the user marks the name as a bond fund or bond ETF.
    asset_class: Mapped[str] = mapped_column(String(16), nullable=False, default="stock", server_default="stock")
    logo_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )


class StockNews(Base):
    """One news article linked to one canonical ledger symbol."""

    __tablename__ = "stock_news"
    __table_args__ = (
        UniqueConstraint("symbol", "dedup_key", name="uq_stock_news_symbol_dedup"),
        Index("ix_stock_news_symbol_published", "symbol", "published_at"),
        Index("ix_stock_news_symbol_session", "symbol", "session_date"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    symbol: Mapped[str] = mapped_column(String(64), nullable=False)
    dedup_key: Mapped[str] = mapped_column(String(64), nullable=False)
    external_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    title: Mapped[str] = mapped_column(String(512), nullable=False)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    source: Mapped[str] = mapped_column(String(128), nullable=False)
    url: Mapped[str | None] = mapped_column(Text, nullable=True)
    published_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    session_date: Mapped[date] = mapped_column(Date, nullable=False)
    category: Mapped[str | None] = mapped_column(String(64), nullable=True)
    sentiment: Mapped[str | None] = mapped_column(String(16), nullable=True)
    metadata_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class ResearchRun(Base):
    __tablename__ = "research_run"
    __table_args__ = (
        Index("ix_research_run_scope_created", "portfolio_id", "market", "created_at"),
        Index("ix_research_run_request_status", "request_key", "status"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    portfolio_id: Mapped[int] = mapped_column(ForeignKey("portfolio.id"), nullable=False)
    market: Mapped[str] = mapped_column(String(8), nullable=False)
    symbol: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    days: Mapped[int] = mapped_column(nullable=False)
    keywords: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    sources_json: Mapped[str] = mapped_column(String(128), nullable=False)
    request_key: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    result_json: Mapped[str | None] = mapped_column(Text().with_variant(MEDIUMTEXT(), "mysql"), nullable=True)
    message: Mapped[str | None] = mapped_column(String(512), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    analysis: Mapped["ResearchAnalysis | None"] = relationship(lazy="selectin")
    tradingagents: Mapped["TradingAgentsAnalysis | None"] = relationship(lazy="selectin")


class ResearchAnalysis(Base):
    __tablename__ = "research_analysis"

    run_id: Mapped[str] = mapped_column(ForeignKey("research_run.id"), primary_key=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    model: Mapped[str] = mapped_column(String(128), nullable=False)
    api: Mapped[str] = mapped_column(String(32), nullable=False)
    input_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    input_json: Mapped[str | None] = mapped_column(Text().with_variant(MEDIUMTEXT(), "mysql"), nullable=True)
    result_json: Mapped[str | None] = mapped_column(Text().with_variant(MEDIUMTEXT(), "mysql"), nullable=True)
    usage_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    message: Mapped[str | None] = mapped_column(String(512), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    result_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class TradingAgentsAnalysis(Base):
    __tablename__ = "tradingagents_analysis"

    run_id: Mapped[str] = mapped_column(ForeignKey("research_run.id"), primary_key=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    model: Mapped[str] = mapped_column(String(128), nullable=False)
    api: Mapped[str] = mapped_column(String(32), nullable=False)
    version: Mapped[str] = mapped_column(String(32), nullable=False)
    input_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    input_json: Mapped[str | None] = mapped_column(Text().with_variant(MEDIUMTEXT(), "mysql"), nullable=True)
    result_json: Mapped[str | None] = mapped_column(Text().with_variant(MEDIUMTEXT(), "mysql"), nullable=True)
    usage_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    model_calls: Mapped[int] = mapped_column(nullable=False, default=0)
    message: Mapped[str | None] = mapped_column(String(512), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    result_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class IndicatorHistoryCache(Base):
    __tablename__ = "indicator_history_cache"

    symbol: Mapped[str] = mapped_column(String(64), primary_key=True)
    payload_blob: Mapped[bytes | None] = mapped_column(
        LargeBinary().with_variant(MEDIUMBLOB(), "mysql"), nullable=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )


class IndicatorTrendCache(Base):
    """Latest precomputed indicator page and monitor state for one held symbol."""

    __tablename__ = "indicator_trend_cache"

    symbol: Mapped[str] = mapped_column(String(64), primary_key=True)
    payload_blob: Mapped[bytes | None] = mapped_column(
        LargeBinary().with_variant(MEDIUMBLOB(), "mysql"), nullable=True
    )
    session_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    snapshot_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_price: Mapped[Decimal | None] = mapped_column(Numeric(20, 6), nullable=True)
    signal_state_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    notified_state_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_count: Mapped[int] = mapped_column(nullable=False, default=0)
    last_error: Mapped[str | None] = mapped_column(String(512), nullable=True)
    error_notified: Mapped[int] = mapped_column(nullable=False, default=0)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )


class DataCollectionIssue(Base):
    __tablename__ = "data_collection_issue"
    __table_args__ = (Index("ix_data_collection_issue_status_time", "status", "updated_at"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    source: Mapped[str] = mapped_column(String(32), nullable=False)
    market: Mapped[str] = mapped_column(String(8), nullable=False, default="")
    symbol: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    code: Mapped[str] = mapped_column(String(64), nullable=False)
    message: Mapped[str] = mapped_column(String(512), nullable=False)
    failure_count: Mapped[int] = mapped_column(nullable=False, default=0)
    episode: Mapped[int] = mapped_column(nullable=False, default=1)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    recovered_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    notified_signature: Mapped[str | None] = mapped_column(String(64), nullable=True)
    notified_status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    notified_episode: Mapped[int | None] = mapped_column(nullable=True)


class PriceCache(Base):
    __tablename__ = "price_cache"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    symbol: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    price: Mapped[Decimal | None] = mapped_column(Numeric(18, 6), nullable=True)
    prev_close: Mapped[Decimal | None] = mapped_column(Numeric(18, 6), nullable=True)
    open_price: Mapped[Decimal | None] = mapped_column(Numeric(18, 6), nullable=True)
    high_price: Mapped[Decimal | None] = mapped_column(Numeric(18, 6), nullable=True)
    low_price: Mapped[Decimal | None] = mapped_column(Numeric(18, 6), nullable=True)
    change_amount: Mapped[Decimal | None] = mapped_column(Numeric(18, 6), nullable=True)
    change_percent: Mapped[Decimal | None] = mapped_column(Numeric(18, 6), nullable=True)
    # Quote/bar time in the US market session. Null when unknown — never invent.
    price_as_of: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    fetched_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class PositionStop(Base):
    __tablename__ = "position_stop"
    __table_args__ = (
        UniqueConstraint("portfolio_id", "symbol", name="uq_position_stop_portfolio_symbol"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    portfolio_id: Mapped[int] = mapped_column(ForeignKey("portfolio.id"), nullable=False)
    symbol: Mapped[str] = mapped_column(String(64), nullable=False)
    stop_price: Mapped[Decimal | None] = mapped_column(Numeric(18, 6), nullable=True)
    stop_qty: Mapped[Decimal | None] = mapped_column(Numeric(18, 6), nullable=True)
    take_profit_price: Mapped[Decimal | None] = mapped_column(Numeric(18, 6), nullable=True)
    # Planned size: share count and/or max cash still allowed in this name.
    target_qty: Mapped[Decimal | None] = mapped_column(Numeric(18, 6), nullable=True)
    max_buy_amount: Mapped[Decimal | None] = mapped_column(Numeric(18, 6), nullable=True)
    # "core" or "satellite". Null means the default for the ticker.
    sleeve: Mapped[str | None] = mapped_column(String(16), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )


class DailyBar(Base):
    """Completed daily OHLCV. Rows are written once and never updated."""

    __tablename__ = "daily_bar"
    __table_args__ = (
        UniqueConstraint("symbol", "bar_date", name="uq_daily_bar_symbol_date"),
        Index("ix_daily_bar_symbol_date", "symbol", "bar_date"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    symbol: Mapped[str] = mapped_column(String(64), nullable=False)
    bar_date: Mapped[date] = mapped_column(Date, nullable=False)
    open: Mapped[Decimal | None] = mapped_column(Numeric(20, 6), nullable=True)
    high: Mapped[Decimal | None] = mapped_column(Numeric(20, 6), nullable=True)
    low: Mapped[Decimal | None] = mapped_column(Numeric(20, 6), nullable=True)
    close: Mapped[Decimal] = mapped_column(Numeric(20, 6), nullable=False)
    volume: Mapped[Decimal] = mapped_column(Numeric(24, 2), nullable=False, default=0)
    dollar: Mapped[Decimal] = mapped_column(Numeric(24, 2), nullable=False, default=0)


class MarketBreadth(Base):
    """Large-cap advance/decline after the US cash session has closed."""

    __tablename__ = "market_breadth"

    session_date: Mapped[date] = mapped_column(Date, primary_key=True)
    count: Mapped[int] = mapped_column(nullable=False, default=0)
    advancers: Mapped[int] = mapped_column(nullable=False, default=0)
    decliners: Mapped[int] = mapped_column(nullable=False, default=0)
    unchanged: Mapped[int] = mapped_column(nullable=False, default=0)
    up_ratio: Mapped[Decimal | None] = mapped_column(Numeric(8, 2), nullable=True)
    median_change: Mapped[Decimal | None] = mapped_column(Numeric(8, 2), nullable=True)
    strong_up: Mapped[int] = mapped_column(nullable=False, default=0)
    strong_down: Mapped[int] = mapped_column(nullable=False, default=0)


class BreadthDay(Base):
    """One completed session of advance/decline and Arms inputs. Written once."""

    __tablename__ = "breadth_day"
    __table_args__ = (PrimaryKeyConstraint("market", "bar_date", "book"),)

    market: Mapped[str] = mapped_column(String(8), primary_key=True)
    bar_date: Mapped[date] = mapped_column(Date, primary_key=True)
    book: Mapped[str] = mapped_column(String(16), primary_key=True, default="legacy")
    advancers: Mapped[int] = mapped_column(nullable=False, default=0)
    decliners: Mapped[int] = mapped_column(nullable=False, default=0)
    unchanged: Mapped[int] = mapped_column(nullable=False, default=0)
    up_ratio: Mapped[Decimal | None] = mapped_column(Numeric(8, 2), nullable=True)
    breadth: Mapped[Decimal | None] = mapped_column(Numeric(8, 2), nullable=True)
    arms: Mapped[Decimal | None] = mapped_column(Numeric(8, 2), nullable=True)
    above_ma20: Mapped[Decimal | None] = mapped_column(Numeric(8, 2), nullable=True)


class ArmsReading(Base):
    """Arms and advance/decline taken once after a session close. Not rewritten."""

    __tablename__ = "arms_reading"
    __table_args__ = (PrimaryKeyConstraint("market", "bar_date", "phase", "book"),)

    market: Mapped[str] = mapped_column(String(8), primary_key=True)
    bar_date: Mapped[date] = mapped_column(Date, primary_key=True)
    phase: Mapped[str] = mapped_column(String(8), primary_key=True)
    book: Mapped[str] = mapped_column(String(16), primary_key=True, default="legacy")
    count: Mapped[int] = mapped_column(nullable=False, default=0)
    advancers: Mapped[int] = mapped_column(nullable=False, default=0)
    decliners: Mapped[int] = mapped_column(nullable=False, default=0)
    unchanged: Mapped[int] = mapped_column(nullable=False, default=0)
    up_ratio: Mapped[Decimal | None] = mapped_column(Numeric(8, 2), nullable=True)
    arms: Mapped[Decimal | None] = mapped_column(Numeric(8, 2), nullable=True)
    median_change: Mapped[Decimal | None] = mapped_column(Numeric(8, 2), nullable=True)
    strong_up: Mapped[int | None] = mapped_column(nullable=True)
    strong_down: Mapped[int | None] = mapped_column(nullable=True)
    universe: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    above_ma20: Mapped[Decimal | None] = mapped_column(Numeric(8, 2), nullable=True)
    # Names with a 19-day close sum, and names that traded. The ratio is shown even when it stays under 90%.
    ma_valid: Mapped[int | None] = mapped_column(nullable=True)
    ma_total: Mapped[int | None] = mapped_column(nullable=True)


class MaAnchor(Base):
    """Sum of the 19 completed closes before a session. Morning and afternoon MA20 share it."""

    __tablename__ = "ma_anchor"
    __table_args__ = (PrimaryKeyConstraint("market", "symbol", "through_date"),)

    market: Mapped[str] = mapped_column(String(8), primary_key=True)
    symbol: Mapped[str] = mapped_column(String(32), primary_key=True)
    through_date: Mapped[date] = mapped_column(Date, primary_key=True)
    close_sum: Mapped[Decimal] = mapped_column(Numeric(20, 4), nullable=False)


class MarketSymbol(Base):
    """One listed name in the full-market bar store, with how far its history has been read."""

    __tablename__ = "market_symbol"
    __table_args__ = (UniqueConstraint("market", "symbol", name="uq_market_symbol"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    market: Mapped[str] = mapped_column(String(8), nullable=False)
    # Same key as the live list: sh601012 for A-shares, the ticker for US names.
    symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    venue: Mapped[int] = mapped_column(nullable=False, default=0)
    # "" still to read, ok, empty when the source has no history, fail after a request error.
    fetch_state: Mapped[str] = mapped_column(String(8), nullable=False, default="")
    bars_from: Mapped[date | None] = mapped_column(Date, nullable=True)
    bars_through: Mapped[date | None] = mapped_column(Date, nullable=True)
    fetched_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class MarketBar(Base):
    """Forward-adjusted (qfq) OHLC, volume in shares, and turnover for one session."""

    __tablename__ = "market_bar"
    __table_args__ = (
        PrimaryKeyConstraint("symbol_id", "bar_date"),
        Index("ix_market_bar_date", "bar_date"),
    )

    symbol_id: Mapped[int] = mapped_column(nullable=False)
    bar_date: Mapped[date] = mapped_column(Date, nullable=False)
    open: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)
    high: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)
    low: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)
    close: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    volume: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    # A-shares only. The US sources give no turnover.
    amount: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)


class DailyNav(Base):
    __tablename__ = "daily_nav"
    __table_args__ = (UniqueConstraint("portfolio_id", "nav_date", name="uq_daily_nav"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    portfolio_id: Mapped[int] = mapped_column(ForeignKey("portfolio.id"), nullable=False)
    nav_date: Mapped[date] = mapped_column(Date, nullable=False)
    total_value: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False, default=0)
    cash: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False, default=0)
    holdings_value: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False, default=0)
    realized_pnl: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False, default=0)
    total_pnl: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False, default=0)
    net_invested: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False, default=0)
    investment_total: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False, default=0)


class DailyReport(Base):
    """One cross-market holdings report for a Shanghai morning."""

    __tablename__ = "daily_report"
    __table_args__ = (UniqueConstraint("report_date", name="uq_daily_report_date"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    report_date: Mapped[date] = mapped_column(Date, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    model: Mapped[str | None] = mapped_column(String(128), nullable=True)
    snapshot_json: Mapped[str | None] = mapped_column(Text().with_variant(MEDIUMTEXT(), "mysql"), nullable=True)
    markdown: Mapped[str | None] = mapped_column(Text().with_variant(MEDIUMTEXT(), "mysql"), nullable=True)
    message: Mapped[str | None] = mapped_column(String(512), nullable=True)
    generated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
