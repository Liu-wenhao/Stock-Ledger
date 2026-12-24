from datetime import date, datetime

from pydantic import BaseModel


class DailyReportSummary(BaseModel):
    report_date: date
    status: str
    model: str | None = None
    message: str | None = None
    generated_at: datetime | None = None


class DailyReportDetail(DailyReportSummary):
    markdown: str | None = None
