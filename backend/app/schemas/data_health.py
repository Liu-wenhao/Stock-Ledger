from datetime import datetime

from pydantic import BaseModel


class DataHealthItem(BaseModel):
    id: str
    source: str
    source_label: str
    market: str
    symbol: str
    status: str
    message: str
    failure_count: int
    first_seen_at: datetime
    updated_at: datetime
    recovered_at: datetime | None = None


class DataHealthResponse(BaseModel):
    enabled: bool
    running: bool
    dingtalk_configured: bool
    checked_at: datetime | None = None
    active_count: int
    items: list[DataHealthItem]
