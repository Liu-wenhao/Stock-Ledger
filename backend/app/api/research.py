from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.database import get_db
from app.schemas.research import ResearchAnalysisRequest, ResearchOptions, ResearchRequest, ResearchRunDetail, ResearchRunSummary, TradingAgentsRequest
from app.services import research, research_ai, trading_agents
from app.services.market_scope import current_market


router = APIRouter(prefix="/api/research", tags=["research"])
settings = get_settings()


@router.get("/options", response_model=ResearchOptions)
def research_options(portfolio_id: int = Query(default=settings.default_portfolio_id, gt=0), db: Session = Depends(get_db)):
    return research.options(db, portfolio_id, current_market())


@router.get("/runs", response_model=list[ResearchRunSummary])
def research_runs(symbol: str | None = Query(default=None, max_length=64), portfolio_id: int = Query(default=settings.default_portfolio_id, gt=0), db: Session = Depends(get_db)):
    return research.list_runs(db, portfolio_id, current_market(), symbol)


@router.get("/runs/{run_id}", response_model=ResearchRunDetail)
def research_run(run_id: str, portfolio_id: int = Query(default=settings.default_portfolio_id, gt=0), db: Session = Depends(get_db)):
    row = research.find_run(db, run_id, portfolio_id, current_market())
    if row is None:
        raise HTTPException(status_code=404, detail="研究记录不存在")
    return research.run_payload(row, detail=True)


@router.post("/runs", status_code=202, response_model=ResearchRunDetail)
def start_research(payload: ResearchRequest, portfolio_id: int = Query(default=settings.default_portfolio_id, gt=0), db: Session = Depends(get_db)):
    try:
        return research.start_run(db, payload, portfolio_id, current_market())
    except (research.ResearchBusy, research_ai.AIBusy) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except research_ai.AIUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/runs/{run_id}/analysis", status_code=202, response_model=ResearchRunDetail)
def analyze_research(run_id: str, payload: ResearchAnalysisRequest | None = None, portfolio_id: int = Query(default=settings.default_portfolio_id, gt=0), db: Session = Depends(get_db)):
    row = research.find_run(db, run_id, portfolio_id, current_market())
    if row is None:
        raise HTTPException(status_code=404, detail="研究记录不存在")
    try:
        reused = research_ai.request_analysis(db, row)
        return research.run_payload(row, detail=True, reused=reused)
    except research_ai.AIBusy as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except research_ai.AIUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/runs/{run_id}/tradingagents", status_code=202, response_model=ResearchRunDetail)
def analyze_tradingagents(run_id: str, payload: TradingAgentsRequest, portfolio_id: int = Query(default=settings.default_portfolio_id, gt=0), db: Session = Depends(get_db)):
    row = research.find_run(db, run_id, portfolio_id, current_market())
    if row is None:
        raise HTTPException(status_code=404, detail="研究记录不存在")
    try:
        reused = trading_agents.request_analysis(db, row)
        return research.run_payload(row, detail=True, reused=reused)
    except trading_agents.TradingAgentsBusy as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except research_ai.AIUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
