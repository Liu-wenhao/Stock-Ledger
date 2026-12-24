from datetime import date

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.schemas.reports import DailyReportDetail, DailyReportSummary
from app.services import daily_report

router = APIRouter(prefix="/api/reports", tags=["reports"])


def _summary(row) -> DailyReportSummary:
    return DailyReportSummary(
        report_date=row.report_date,
        status=row.status,
        model=row.model,
        message=row.message,
        generated_at=row.generated_at,
    )


def _detail(row) -> DailyReportDetail:
    return DailyReportDetail(
        report_date=row.report_date,
        status=row.status,
        model=row.model,
        message=row.message,
        generated_at=row.generated_at,
        markdown=row.markdown,
    )


@router.get("", response_model=list[DailyReportSummary])
def reports(db: Session = Depends(get_db)):
    return [_summary(row) for row in daily_report.list_reports(db)]


@router.get("/{report_date}", response_model=DailyReportDetail)
def report_detail(report_date: date, db: Session = Depends(get_db)):
    row = daily_report.find_report(db, report_date)
    if row is None:
        raise HTTPException(status_code=404, detail="这一天还没有报告")
    return _detail(row)


@router.post("/generate", response_model=DailyReportDetail)
def generate_report(db: Session = Depends(get_db)):
    try:
        row = daily_report.run_daily_report(db, force=True)
    except daily_report.ReportBusy as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return _detail(row)
