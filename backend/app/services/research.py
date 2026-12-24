from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import hashlib
import ipaddress
import json
import logging
import math
import os
from pathlib import Path
import re
import subprocess
import tempfile
import threading
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
import uuid

from sqlalchemy.orm import Session, selectinload

from app.core.config import get_settings
from app.core.database import SessionLocal
from app.models.entities import Portfolio, ResearchAnalysis, ResearchRun, SymbolMeta, TradingAgentsAnalysis
from app.schemas.research import ResearchRequest
from app.services import research_ai, trading_agents
from app.services.position_scope import position_symbols
from app.services.symbols import split_symbol


ROOT = Path(__file__).resolve().parents[3]
ACTIVE_STATUSES = ("queued", "running")
SOURCES = {
    "news": {"label": "股票资讯", "tool": "Agent-Reach", "note": "免费公开网页搜索；仅收集标题、摘要与原文链接。"},
    "social": {"label": "公开舆情", "tool": "last30days + Agent-Reach", "note": "HN、美股 StockTwits 与公开社交网页索引；不登录、不导入浏览器 Cookie。"},
    "company": {"label": "公司资料", "tool": "Scrapling", "note": "只解析 TradingView 允许读取的公开静态页面；ETF 不保证有公司财务资料。"},
}
TV_EXCHANGES = {
    "COHR": "NYSE", "HIMX": "NASDAQ", "NASA": "AMEX", "EWT": "AMEX",
    "CRCA": "AMEX", "CRCD": "CBOE", "NRIX": "NASDAQ", "OKLS": "AMEX",
    "PSQ": "AMEX", "QID": "AMEX", "SOXS": "AMEX", "SSG": "AMEX",
    "RKLX": "NASDAQ", "TSLQ": "NASDAQ", "SPCX": "NASDAQ", "XE": "NASDAQ",
}
logger = logging.getLogger(__name__)
_lock = threading.RLock()
_workers: dict[str, threading.Thread] = {}
_processes: set[subprocess.Popen] = set()
_stopping = False


class ResearchBusy(ValueError):
    pass


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def tools_dir() -> Path:
    configured = get_settings().research_tools_dir.strip()
    return Path(configured).resolve() if configured else ROOT / ".tools" / "research"


def tools_python(directory: Path) -> Path:
    return directory / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def source_options() -> list[dict]:
    directory = tools_dir()
    packages = [directory / ".venv" / "Lib" / "site-packages", *directory.glob(".venv/lib/python*/site-packages")]
    python_ready = tools_python(directory).is_file()
    agent_ready = python_ready and any((package / "agent_reach" / "channels" / "web.py").is_file() for package in packages)
    last_ready = all((directory / "last30days" / "skills" / "last30days" / "scripts" / "lib" / filename).is_file() for filename in ("hackernews.py", "stocktwits.py"))
    ready = {
        "news": agent_ready,
        "social": agent_ready and python_ready and last_ready,
        "company": python_ready and any((package / "scrapling" / "__init__.py").is_file() for package in packages),
    }
    return [{"key": key, **config, "available": ready[key]} for key, config in SOURCES.items()]


def company_url(symbol: str) -> str | None:
    exchange, ticker = split_symbol(symbol)
    if not ticker or not re.fullmatch(r"[A-Z0-9][A-Z0-9.-]*", ticker):
        return None
    exchange = TV_EXCHANGES.get(ticker, exchange)
    if exchange and not re.fullmatch(r"[A-Z][A-Z0-9]*", exchange):
        return None
    route = f"{exchange}-{ticker}" if exchange else ticker
    return f"https://cn.tradingview.com/symbols/{route}/"


def options(db: Session, portfolio_id: int, market: str) -> dict:
    from app.services import hithink_finance

    symbols = position_symbols(db, portfolio_id, market, include_closed=True)
    held = set(position_symbols(db, portfolio_id, market, include_closed=False))
    names = {row.symbol: row.name for row in db.query(SymbolMeta).filter(SymbolMeta.symbol.in_(symbols)).all()} if symbols else {}
    return {
        "symbols": [{"symbol": symbol, "name": names.get(symbol), "closed": symbol not in held, "company_url": company_url(symbol)} for symbol in symbols],
        "sources": source_options(),
        "enhancements": {"hithink_finance": hithink_finance.status()},
        "ai": research_ai.options(),
        "tradingagents": trading_agents.options(),
    }


def _aware(value: datetime | None) -> datetime | None:
    return value.replace(tzinfo=timezone.utc) if value else None


def run_payload(row: ResearchRun, *, detail: bool = False, reused: bool = False) -> dict:
    result = json.loads(row.result_json or "{}")
    payload = {
        "id": row.id, "symbol": row.symbol, "name": row.name, "days": row.days,
        "keywords": row.keywords, "sources": json.loads(row.sources_json), "status": row.status,
        "created_at": _aware(row.created_at), "started_at": _aware(row.started_at),
        "finished_at": _aware(row.finished_at), "item_count": len(result.get("materials", [])),
        "message": row.message, "reused": reused,
        "analysis_status": row.analysis.status if row.analysis else None,
        "tradingagents_status": row.tradingagents.status if row.tradingagents else None,
    }
    if detail:
        payload.update(source_results=result.get("source_results", []), materials=result.get("materials", []))
        payload["analysis"] = research_ai.analysis_payload(row.analysis)
        payload["tradingagents"] = trading_agents.analysis_payload(row.tradingagents)
    return payload


def list_runs(db: Session, portfolio_id: int, market: str, symbol: str | None) -> list[dict]:
    query = db.query(ResearchRun).options(selectinload(ResearchRun.analysis).load_only(ResearchAnalysis.run_id, ResearchAnalysis.status), selectinload(ResearchRun.tradingagents).load_only(TradingAgentsAnalysis.run_id, TradingAgentsAnalysis.status)).filter(ResearchRun.portfolio_id == portfolio_id, ResearchRun.market == market)
    if symbol:
        query = query.filter(ResearchRun.symbol == symbol)
    return [run_payload(row) for row in query.order_by(ResearchRun.created_at.desc(), ResearchRun.id.desc()).limit(20).all()]


def find_run(db: Session, run_id: str, portfolio_id: int, market: str) -> ResearchRun | None:
    return db.query(ResearchRun).filter(ResearchRun.id == run_id, ResearchRun.portfolio_id == portfolio_id, ResearchRun.market == market).first()


def start_run(db: Session, request: ResearchRequest, portfolio_id: int, market: str) -> dict:
    if not db.get(Portfolio, portfolio_id):
        raise ValueError("投资组合不存在")
    scope = options(db, portfolio_id, market)
    chosen = next((item for item in scope["symbols"] if item["symbol"] == request.symbol.upper()), None)
    if chosen is None:
        raise ValueError("只能研究本市场的持仓或已清仓标的")
    for source in scope["sources"]:
        if source["key"] in request.sources and not source["available"]:
            raise ValueError(f"{source['tool']} 尚未安装，请先安装隔离采集组件")
    if request.analyze:
        research_ai.configuration()
    request_key = hashlib.sha256(json.dumps([portfolio_id, market, chosen["symbol"], request.days, request.keywords, request.sources, utc_now().date().isoformat()], ensure_ascii=False).encode()).hexdigest()
    with _lock:
        if _stopping:
            raise ResearchBusy("采集服务正在停止，请稍后重试")
        db.rollback()
        existing = db.query(ResearchRun).filter(ResearchRun.request_key == request_key, ResearchRun.status.in_(ACTIVE_STATUSES)).first()
        if existing:
            if request.analyze:
                research_ai.request_analysis(db, existing, wait_for_collection=True)
            return run_payload(existing, detail=True, reused=True)
        if db.query(ResearchRun).filter(ResearchRun.status.in_(ACTIVE_STATUSES)).count() >= 2:
            raise ResearchBusy("已有两个采集任务运行中，请完成后再开始")
        row = ResearchRun(
            id=uuid.uuid4().hex, portfolio_id=portfolio_id, market=market, symbol=chosen["symbol"],
            name=chosen["name"], days=request.days, keywords=request.keywords,
            sources_json=json.dumps(request.sources), request_key=request_key, status="queued", created_at=utc_now(),
            result_json=json.dumps({"source_results": [{"key": source, **SOURCES[source], "status": "queued", "count": 0} for source in request.sources], "materials": []}, ensure_ascii=False),
        )
        db.add(row)
        db.commit()
        if request.analyze:
            try:
                research_ai.request_analysis(db, row, wait_for_collection=True)
            except (research_ai.AIBusy, research_ai.AIUnavailable):
                db.delete(row)
                db.commit()
                raise
        payload = run_payload(row, detail=True)
        try:
            _dispatch(row.id)
        except RuntimeError:
            row.status = "failed"
            row.message = "后台任务启动失败，请重新手动采集"
            row.finished_at = utc_now()
            db.commit()
            research_ai.finish_collection(row.id)
            return run_payload(row, detail=True)
        return payload


def _dispatch(run_id: str) -> None:
    worker = threading.Thread(target=collect_run, args=(run_id,), name=f"research-{run_id[:8]}", daemon=True)
    _workers[run_id] = worker
    worker.start()


def clean_environment(directory: Path) -> dict[str, str]:
    home = directory / "home"
    environment = {key: os.environ[key] for key in ("SystemRoot", "WINDIR", "TEMP", "TMP", "TMPDIR") if key in os.environ}
    environment.update({
        "PATH": str(tools_python(directory).parent), "HOME": str(home), "USERPROFILE": str(home),
        "APPDATA": str(home / "AppData"), "LOCALAPPDATA": str(home / "LocalAppData"),
        "LAST30DAYS_CONFIG_DIR": "", "LAST30DAYS_SKIP_KEYCHAIN": "1", "NO_COLOR": "1",
    })
    return environment


def collect_source(source: str, inputs: dict) -> dict:
    directory = tools_dir()
    argv = [str(tools_python(directory)), "-I", "-X", "utf8", str(ROOT / "backend" / "scripts" / "collect_research.py"), source, str(directory / "last30days" / "skills" / "last30days" / "scripts")]
    with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as errors:
        with _lock:
            if _stopping:
                return {"status": "failed", "note": "任务被中断，未自动重试", "items": []}
            process = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=output, stderr=errors, cwd=directory, env=clean_environment(directory), creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
            _processes.add(process)
        try:
            process.communicate(input=json.dumps(inputs, ensure_ascii=False).encode("utf-8"), timeout=75)
            output.seek(0)
            raw = output.read(512_001)
            if len(raw) > 512_000:
                return {"status": "failed", "note": "返回内容超过限制，已停止读取", "items": []}
            result = json.loads(raw.decode("utf-8"))
            if not isinstance(result, dict) or not isinstance(result.get("items"), list):
                raise ValueError("invalid collector output")
            return result
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()
            return {"status": "failed", "note": "该来源采集超时，未自动重试", "items": []}
        except (ValueError, UnicodeError):
            return {"status": "failed", "note": "采集组件未返回有效材料，请检查隔离安装", "items": []}
        finally:
            with _lock:
                _processes.discard(process)


def safe_link(value: object) -> str | None:
    try:
        parts = urlsplit(str(value or "").strip())
        hostname = (parts.hostname or "").lower().rstrip(".")
        if parts.scheme not in {"https", "http"} or not hostname or parts.username or parts.password or parts.port not in {None, 80, 443}:
            return None
        if hostname == "localhost" or hostname.endswith((".localhost", ".local", ".internal")) or "." not in hostname:
            return None
        try:
            if not ipaddress.ip_address(hostname).is_global:
                return None
        except ValueError:
            pass
        query = [(key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True) if not key.lower().startswith("utm_") and key.lower() not in {"fbclid", "gclid"}]
        return urlunsplit((parts.scheme, parts.netloc.lower(), parts.path, urlencode(query), ""))[:4096]
    except ValueError:
        return None


def publication(value: object) -> tuple[str | None, str]:
    raw = str(value or "").strip()
    if not raw:
        return None, "unknown"
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
            return date.fromisoformat(raw).isoformat(), "date"
        stamp = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            return stamp.date().isoformat(), "date"
        return stamp.astimezone(timezone.utc).isoformat(), "time"
    except ValueError:
        return None, "unknown"


def normalize_materials(items: list, source: str, since: date, through: date) -> list[dict]:
    normalized = []
    seen = set()
    for item in items[:60]:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()[:512]
        if not title:
            continue
        published, precision = publication(item.get("published_at"))
        if source != "company" and published and not since <= date.fromisoformat(published[:10]) <= through:
            continue
        url = safe_link(item.get("url"))
        identity = hashlib.sha256(f"{source}|{url or title}".encode()).hexdigest()[:24]
        if identity in seen:
            continue
        seen.add(identity)
        engagement = item.get("engagement") or {}
        fields = item.get("fields") or []
        normalized.append({
            "id": identity, "category": source, "source": str(item.get("source") or SOURCES[source]["tool"])[:128],
            "title": title, "url": url, "published_at": published, "date_precision": precision,
            "fetched_at": _aware(utc_now()).isoformat(), "summary": str(item.get("summary") or "")[:2000],
            "content": str(item.get("content") or "")[:12000], "author": str(item["author"])[:128] if item.get("author") else None,
            "engagement": {key: max(0, min(int(value), 2_000_000_000)) for key, value in engagement.items() if key in {"likes", "comments", "points", "reshares"} and isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)} if isinstance(engagement, dict) else {},
            "fields": [{"label": str(field.get("label") or "")[:80], "value": str(field.get("value") or "")[:1200]} for field in fields[:30] if isinstance(field, dict)] if isinstance(fields, list) else [],
        })
    return normalized[:40]


def _save_result(run_id: str, result: dict, session_factory, status: str | None = None, message: str | None = None) -> None:
    with session_factory() as db:
        row = db.get(ResearchRun, run_id)
        if row is None or row.status not in ACTIVE_STATUSES:
            return
        row.result_json = json.dumps(result, ensure_ascii=False)
        if status:
            row.status = status
            row.message = message
            row.finished_at = utc_now()
        db.commit()


def collect_run(run_id: str, session_factory=SessionLocal) -> None:
    result = {"source_results": [], "materials": []}
    try:
        with session_factory() as db:
            row = db.get(ResearchRun, run_id)
            if row is None or row.status != "queued":
                return
            row.status = "running"
            row.started_at = utc_now()
            db.commit()
            sources = json.loads(row.sources_json)
            through = row.created_at.date()
            since = through - timedelta(days=row.days - 1)
            ticker = split_symbol(row.symbol)[1]
            query = " ".join(part for part in (row.name or ticker, ticker if row.name else "", row.keywords) if part)
            inputs = {"symbol": row.symbol, "market": row.market, "query": query, "since": since.isoformat(), "through": through.isoformat(), "company_url": company_url(row.symbol)}
            result["source_results"] = [{"key": source, **SOURCES[source], "status": "queued", "count": 0} for source in sources]
        for entry in result["source_results"]:
            if _stopping:
                _save_result(run_id, result, session_factory, "interrupted", "服务停止导致采集中断；已收集材料保留，请手动重试")
                return
            entry["status"] = "running"
            _save_result(run_id, result, session_factory)
            try:
                collected = collect_source(entry["key"], inputs)
                materials = normalize_materials(collected["items"], entry["key"], since, through)
                if entry["key"] == "company" and inputs.get("market") == "cn":
                    try:
                        from app.services import hithink_finance

                        fields = hithink_finance.fetch_financial_fields(inputs["symbol"]) if hithink_finance.configured() else []
                        if fields:
                            materials.extend(normalize_materials([{
                                "source": "同花顺金融数据",
                                "title": f"{inputs.get('symbol')} 财务报表摘录",
                                "summary": "同花顺 Financial-API 公开财报与指标摘录；报告期与字段名保留原文，不替代行情数据库。",
                                "fields": fields,
                            }], "company", since, through))
                            note = str(collected.get("note") or "")
                            collected["note"] = (note + " 已附加同花顺财务摘录。" if note else "已附加同花顺财务摘录。").strip()
                            if collected.get("status") == "failed":
                                collected["status"] = "partial"
                    except Exception:
                        logger.warning("同花顺财务增强失败 %s", inputs.get("symbol"))
                entry.update(status=collected.get("status") if collected.get("status") in {"completed", "partial", "failed"} else "failed", count=len(materials), note=str(collected.get("note") or "")[:1000])
                result["materials"].extend(materials)
            except Exception:
                entry.update(status="failed", note="该来源采集失败，已保存其他来源材料；未自动重试")
            _save_result(run_id, result, session_factory)
        statuses = [entry["status"] for entry in result["source_results"]]
        status = "completed" if all(value == "completed" for value in statuses) else "failed" if all(value == "failed" for value in statuses) else "partial"
        _save_result(run_id, result, session_factory, status, "只收集公开材料；未调用 AI 模型，不构成投资建议")
    except Exception:
        logger.error("research task failed: %s", run_id)
        _save_result(run_id, result, session_factory, "failed", "任务异常，已有材料保留，请手动重试")
    finally:
        try:
            research_ai.finish_collection(run_id, session_factory)
        except Exception:
            logger.warning("research AI handoff failed: %s", run_id)
        with _lock:
            _workers.pop(run_id, None)


def recover_runs(db: Session) -> None:
    global _stopping
    _stopping = False
    rows = db.query(ResearchRun).filter(ResearchRun.status.in_(ACTIVE_STATUSES)).all()
    for row in rows:
        row.status = "interrupted"
        row.message = "服务重启导致任务中断；已保存材料保留，不自动再次采集"
        result = json.loads(row.result_json or "{}")
        for entry in result.get("source_results", []):
            if entry.get("status") in ACTIVE_STATUSES:
                entry.update(status="failed", note="服务重启导致此来源中断，未自动重试")
        row.result_json = json.dumps(result, ensure_ascii=False)
        row.finished_at = utc_now()
    if rows:
        db.commit()


def stop_research() -> None:
    global _stopping
    with _lock:
        _stopping = True
        for process in tuple(_processes):
            if process.poll() is None:
                process.terminate()
