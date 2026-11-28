from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


ResearchSource = Literal["news", "social", "company"]
ResearchStatus = Literal["queued", "running", "completed", "partial", "failed", "interrupted"]
ResearchAnalysisStatus = Literal["waiting", "queued", "running", "completed", "failed", "interrupted", "skipped"]


class ResearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    symbol: str = Field(min_length=1, max_length=64)
    days: Literal[7, 30] = 30
    keywords: str = Field(default="", max_length=120)
    sources: list[ResearchSource] = Field(default_factory=lambda: ["news", "social", "company"], min_length=1, max_length=3)
    analyze: bool = False

    @field_validator("symbol", "keywords")
    @classmethod
    def clean_text(cls, value: str) -> str:
        if any(ord(character) < 32 for character in value):
            raise ValueError("不能包含控制字符")
        return value.strip()

    @field_validator("sources")
    @classmethod
    def ordered_sources(cls, value: list[ResearchSource]) -> list[ResearchSource]:
        return [source for source in ("news", "social", "company") if source in value]


class ResearchSymbol(BaseModel):
    symbol: str
    name: str | None = None
    closed: bool = False
    company_url: str | None = None


class ResearchSourceOption(BaseModel):
    key: ResearchSource
    label: str
    tool: str
    available: bool
    note: str


class ResearchAIOptions(BaseModel):
    configured: bool = False
    provider: str = ""
    model: str = ""
    api: str = "responses"
    note: str = ""


class ResearchOptions(BaseModel):
    symbols: list[ResearchSymbol]
    sources: list[ResearchSourceOption]
    ai: ResearchAIOptions = Field(default_factory=ResearchAIOptions)
    tradingagents: "TradingAgentsOptions" = Field(default_factory=lambda: TradingAgentsOptions())


class ResearchField(BaseModel):
    label: str
    value: str


class ResearchMaterial(BaseModel):
    id: str
    category: ResearchSource
    source: str
    title: str
    url: str | None = None
    published_at: str | None = None
    date_precision: Literal["time", "date", "unknown"] = "unknown"
    fetched_at: datetime
    summary: str = ""
    content: str = ""
    author: str | None = None
    engagement: dict[str, int] = Field(default_factory=dict)
    fields: list[ResearchField] = Field(default_factory=list)


class ResearchSourceResult(BaseModel):
    key: ResearchSource
    label: str
    tool: str
    status: Literal["queued", "running", "completed", "partial", "failed"]
    count: int = 0
    note: str = ""


class ResearchAnalysisFinding(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    category: Literal["event", "positive", "negative", "risk", "social", "verify"]
    basis: Literal["reported", "opinion", "inference", "gap"]
    title: str = Field(min_length=1, max_length=160)
    detail: str = Field(min_length=1, max_length=1800)
    source_ids: list[str] = Field(max_length=8)


class ResearchAnalysisRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ResearchAnalysisReport(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    summary: str = Field(min_length=1, max_length=1600)
    sentiment: Literal["positive", "negative", "mixed", "neutral", "insufficient"]
    confidence: Literal["low", "medium", "high"]
    summary_source_ids: list[str] = Field(max_length=8)
    findings: list[ResearchAnalysisFinding] = Field(max_length=24)
    limitations: list[str] = Field(max_length=12)

    @field_validator("limitations")
    @classmethod
    def bounded_limitations(cls, value: list[str]) -> list[str]:
        if any(not item.strip() or len(item) > 600 for item in value):
            raise ValueError("分析局限内容无效或过长")
        return value


class ResearchAIUsage(BaseModel):
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None


class ResearchAnalysisDetail(BaseModel):
    status: ResearchAnalysisStatus
    model: str
    api: str
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    result_at: datetime | None = None
    result_model: str | None = None
    input_material_count: int = 0
    total_material_count: int = 0
    input_truncated: bool = False
    result: ResearchAnalysisReport | None = None
    usage: ResearchAIUsage = Field(default_factory=ResearchAIUsage)
    message: str | None = None


class ResearchRunSummary(BaseModel):
    id: str
    symbol: str
    name: str | None = None
    days: int
    keywords: str
    sources: list[ResearchSource]
    status: ResearchStatus
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    item_count: int = 0
    message: str | None = None
    reused: bool = False
    analysis_status: ResearchAnalysisStatus | None = None
    tradingagents_status: ResearchAnalysisStatus | None = None


class ResearchRunDetail(ResearchRunSummary):
    source_results: list[ResearchSourceResult] = Field(default_factory=list)
    materials: list[ResearchMaterial] = Field(default_factory=list)
    analysis: ResearchAnalysisDetail | None = None
    tradingagents: "TradingAgentsDetail | None" = None


class TradingAgentsOptions(BaseModel):
    available: bool = False
    installed: bool = False
    version: str = "0.7.1"
    provider: str = ""
    model: str = ""
    api: str = "responses"
    max_model_calls: int = 24
    max_output_tokens: int = 2048
    timeout_seconds: int = 900
    note: str = ""


class TradingAgentsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    confirmed: Literal[True]

    @field_validator("confirmed", mode="before")
    @classmethod
    def explicit_confirmation(cls, value):
        if value is not True:
            raise ValueError("必须明确确认多轮模型额度")
        return value


class TradingAgentSection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str = Field(min_length=1, max_length=40)
    title: str = Field(min_length=1, max_length=80)
    content: str = Field(min_length=1, max_length=18000)


class TradingAgentsReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    analysis_date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    ticker: str = Field(min_length=1, max_length=64)
    rating: Literal["Buy", "Overweight", "Hold", "Underweight", "Sell"] | None = None
    sections: list[TradingAgentSection] = Field(min_length=1, max_length=12)
    source_ids: list[str] = Field(max_length=60)
    limitations: list[str] = Field(max_length=12)


class TradingAgentsDetail(BaseModel):
    status: ResearchAnalysisStatus
    model: str
    api: str
    version: str
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    result_at: datetime | None = None
    result_model: str | None = None
    input_material_count: int = 0
    bar_count: int = 0
    latest_bar_date: str | None = None
    model_calls: int = 0
    result: TradingAgentsReport | None = None
    usage: ResearchAIUsage = Field(default_factory=ResearchAIUsage)
    message: str | None = None


ResearchOptions.model_rebuild()
ResearchRunDetail.model_rebuild()
