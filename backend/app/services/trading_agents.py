from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import logging
import math
import os
from pathlib import Path
import queue
import subprocess
import tempfile
import threading
import time
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.database import SessionLocal
from app.models.entities import DailyBar, MarketBar, MarketSymbol, ResearchRun, SymbolMeta, TradingAgentsAnalysis
from app.schemas.research import TradingAgentsReport
from app.services import research_ai
from app.services.bars import bar_key, cn_frozen, frozen_through, hk_frozen
from app.services.market_bars import store_key
from app.services.position_scope import position_symbols


VERSION = "0.7.1"
ADAPTER_VERSION = "1"
ROOT = Path(__file__).resolve().parents[3]
ACTIVE_STATUSES = ("queued", "running")
logger = logging.getLogger(__name__)
_lock = threading.RLock()
_workers: dict[str, threading.Thread] = {}
_processes: dict[str, subprocess.Popen] = {}
_stopping = False


class TradingAgentsBusy(ValueError):
    pass


class TradingAgentsError(ValueError):
    pass


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _aware(value: datetime | None) -> datetime | None:
    return value.replace(tzinfo=timezone.utc) if value else None


def tools_dir() -> Path:
    configured = get_settings().tradingagents_tools_dir.strip()
    return Path(configured).expanduser().resolve() if configured else ROOT.parent / "trading-agents"


def tools_python(directory: Path) -> Path:
    return directory / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def installed(directory: Path) -> bool:
    packages = [directory / ".venv" / "Lib" / "site-packages", *directory.glob(".venv/lib/python*/site-packages")]
    return tools_python(directory).is_file() and any((package / "tradingagents" / "graph" / "trading_graph.py").is_file() for package in packages)


def options() -> dict:
    config = get_settings()
    ai = research_ai.options()
    ready = installed(tools_dir())
    return {
        "available": ready and ai["configured"], "installed": ready, "version": VERSION,
        "provider": ai["provider"], "model": ai["model"], "api": ai["api"],
        "max_model_calls": config.tradingagents_max_model_calls,
        "max_output_tokens": config.tradingagents_max_output_tokens,
        "timeout_seconds": config.tradingagents_timeout_seconds,
        "note": "只在确认后运行官方多智能体流程；读取已保存资讯和已收盘日线，不自动交易、补取行情或反思历史。" if ready and ai["configured"] else ai["note"] if ready else "TradingAgents 尚未隔离安装，请运行 python scripts/install_tradingagents.py 后重启后端。",
    }


def configuration():
    config = research_ai.configuration()
    if not installed(tools_dir()):
        raise research_ai.AIUnavailable("TradingAgents 尚未隔离安装，请运行 python scripts/install_tradingagents.py。")
    return config


def _number(value, *, positive: bool = False) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and (not positive or number > 0) else None


def stored_bars(db: Session, run: ResearchRun) -> tuple[list[dict], str, str]:
    through = {"cn": cn_frozen, "hk": hk_frozen, "us": frozen_through}[run.market]()
    rows = db.query(MarketBar).join(MarketSymbol, MarketSymbol.id == MarketBar.symbol_id).filter(
        MarketSymbol.market == run.market, MarketSymbol.symbol == store_key(run.market, run.symbol),
        MarketBar.bar_date <= through,
    ).order_by(MarketBar.bar_date.desc()).limit(260).all()
    source = "market_bar（全市场数据库口径）"
    if not rows:
        rows = db.query(DailyBar).filter(DailyBar.symbol == bar_key(run.symbol), DailyBar.bar_date <= through).order_by(DailyBar.bar_date.desc()).limit(260).all()
        source = "daily_bar（标的历史存档口径）"
    result = []
    for row in reversed(rows):
        close = _number(row.close, positive=True)
        if close is None:
            continue
        result.append({
            "d": row.bar_date.isoformat(), "o": _number(row.open, positive=True),
            "h": _number(row.high, positive=True), "l": _number(row.low, positive=True),
            "c": close, "v": _number(row.volume),
        })
    return result, source, through.isoformat()


def build_snapshot(db: Session, run: ResearchRun) -> dict:
    snapshot = research_ai.build_snapshot(run)
    original_count = len(snapshot["materials"])
    snapshot["materials"] = snapshot["materials"][:24]
    for material in snapshot["materials"]:
        snapshot["input_truncated"] |= len(material["summary"]) > 600 or len(material["content"]) > 800
        material["summary"] = material["summary"][:600]
        material["content"] = material["content"][:800]
    snapshot["input_truncated"] |= len(snapshot["materials"]) < original_count
    if not snapshot["materials"]:
        raise ValueError("请先采集并保存该标的的资讯，再运行 TradingAgents。")
    bars, source, through = stored_bars(db, run)
    if not bars:
        raise ValueError("本地没有该标的的已收盘日线，请先补存历史；TradingAgents 不会同步拉取行情。")
    meta = db.query(SymbolMeta).filter(SymbolMeta.symbol == run.symbol).first()
    ticker = meta.yahoo_symbol if meta and meta.yahoo_symbol else bar_key(run.symbol)
    zone = {"cn": "Asia/Shanghai", "hk": "Asia/Hong_Kong", "us": "America/New_York"}[run.market]
    snapshot.update({
        "ticker": ticker, "analysis_date": datetime.now(ZoneInfo(zone)).date().isoformat(),
        "bars": bars, "bar_source": source, "bar_through": through,
        "currency": meta.currency if meta and meta.currency else {"cn": "CNY", "hk": "HKD", "us": "USD"}[run.market],
        "material_snapshot_at": run.finished_at.isoformat() if run.finished_at else run.created_at.isoformat(),
    })
    while len(json.dumps(snapshot, ensure_ascii=False)) > 50000 and len(snapshot["materials"]) > 1:
        snapshot["materials"].pop()
        snapshot["input_truncated"] = True
    return snapshot


def _input_hash(snapshot: dict, config) -> str:
    content = [ADAPTER_VERSION, VERSION, config.research_ai_base_url.strip().rstrip("/"), config.research_ai_model.strip(), config.research_ai_api, config.tradingagents_max_model_calls, config.tradingagents_max_output_tokens, snapshot]
    return hashlib.sha256(json.dumps(content, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def analysis_payload(row: TradingAgentsAnalysis | None) -> dict | None:
    if row is None:
        return None
    snapshot = json.loads(row.input_json or "{}")
    saved = json.loads(row.result_json or "{}")
    bars = snapshot.get("bars", [])
    return {
        "status": row.status, "model": row.model, "api": row.api, "version": row.version,
        "created_at": _aware(row.created_at), "started_at": _aware(row.started_at), "finished_at": _aware(row.finished_at), "result_at": _aware(row.result_at),
        "result_model": saved.get("model"), "input_material_count": len(snapshot.get("materials", [])),
        "bar_count": len(bars), "latest_bar_date": bars[-1]["d"] if bars else None,
        "model_calls": row.model_calls, "result": saved.get("report"),
        "usage": json.loads(row.usage_json or "{}"), "message": row.message,
    }


def request_analysis(db: Session, run: ResearchRun) -> bool:
    with _lock:
        if _stopping:
            raise TradingAgentsBusy("TradingAgents 服务正在停止，请稍后重试。")
        db.rollback()
        row = db.get(TradingAgentsAnalysis, run.id)
        if row and row.status in ACTIVE_STATUSES:
            return True
        if run.status in ACTIVE_STATUSES:
            raise TradingAgentsBusy("请等待资讯采集完成后再运行 TradingAgents。")
        if run.symbol not in position_symbols(db, run.portfolio_id, run.market, include_closed=True):
            raise ValueError("只能分析本市场的持仓或已清仓标的。")
        config = configuration()
        snapshot = build_snapshot(db, run)
        fingerprint = _input_hash(snapshot, config)
        if row and row.status == "completed" and row.input_hash == fingerprint:
            return True
        if db.query(TradingAgentsAnalysis).filter(TradingAgentsAnalysis.status.in_(ACTIVE_STATUSES)).count():
            raise TradingAgentsBusy("已有一个 TradingAgents 任务运行中，请完成后再开始。")
        if row is None:
            row = TradingAgentsAnalysis(run_id=run.id, created_at=utc_now())
            run.tradingagents = row
            db.add(row)
        row.status, row.model, row.api, row.version = "queued", config.research_ai_model.strip(), config.research_ai_api, VERSION
        row.input_hash, row.input_json = fingerprint, json.dumps(snapshot, ensure_ascii=False)
        row.started_at = row.finished_at = None
        row.model_calls = 0
        row.usage_json = None
        row.message = "已确认多轮模型额度并排入后台；不下单、不自动重试，刷新只读取本地状态。"
        db.commit()
        try:
            _dispatch(run.id)
        except RuntimeError:
            row.status, row.finished_at = "failed", utc_now()
            row.message = "后台任务启动失败，未调用模型，请手动重试。"
            db.commit()
        return False


def _dispatch(run_id: str) -> None:
    worker = threading.Thread(target=analyze_run, args=(run_id,), name=f"tradingagents-{run_id[:8]}", daemon=True)
    _workers[run_id] = worker
    worker.start()


def clean_environment(directory: Path, config) -> dict[str, str]:
    home = directory / "home"
    environment = {key: os.environ[key] for key in ("SystemRoot", "WINDIR", "TEMP", "TMP", "TMPDIR", "SSL_CERT_FILE") if key in os.environ}
    environment.update({
        "PATH": str(tools_python(directory).parent), "HOME": str(home), "USERPROFILE": str(home),
        "APPDATA": str(home / "AppData"), "LOCALAPPDATA": str(home / "LocalAppData"),
        "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1", "PYTHONNOUSERSITE": "1",
        "LANGSMITH_TRACING": "false", "LANGCHAIN_TRACING_V2": "false", "TRADINGAGENTS_NO_UPDATE_CHECK": "1",
        "LEDGER_RESEARCH_AI_KEY": config.research_ai_api_key.get_secret_value().strip(),
    })
    return environment


def _run_isolated(run_id: str, snapshot: dict, config, progress) -> dict:
    directory = tools_dir()
    workspace_root = directory / "runs"
    workspace_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="ledger-", dir=workspace_root) as workspace:
        payload = {
            "snapshot": snapshot, "base_url": config.research_ai_base_url.strip().rstrip("/"),
            "model": config.research_ai_model.strip(), "api": config.research_ai_api,
            "max_model_calls": config.tradingagents_max_model_calls, "max_output_tokens": config.tradingagents_max_output_tokens,
            "request_timeout": config.research_ai_timeout_seconds, "workspace": workspace,
        }
        process = subprocess.Popen(
            [str(tools_python(directory)), "-X", "utf8", "-u", str(ROOT / "backend" / "scripts" / "run_tradingagents.py")],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
            cwd=workspace, env=clean_environment(directory, config),
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        with _lock:
            if _stopping:
                process.kill()
                process.wait()
                raise TradingAgentsError("服务正在停止，未自动重新运行。")
            _processes[run_id] = process
        messages = queue.Queue()

        def read_output():
            size = 0
            for line in iter(lambda: process.stdout.readline(300000), ""):
                size += len(line)
                if size > 800000:
                    messages.put({"type": "error", "message": "模型报告超过保存限制，已有结果保留。"})
                    break
                try:
                    item = json.loads(line)
                    if isinstance(item, dict):
                        messages.put(item)
                except ValueError:
                    continue
            messages.put(None)

        reader = threading.Thread(target=read_output, daemon=True)
        reader.start()

        def write_input():
            try:
                process.stdin.write(json.dumps(payload, ensure_ascii=False))
                process.stdin.close()
            except (OSError, ValueError):
                messages.put({"type": "error", "message": "隔离进程未能读取输入，已有结果保留，未自动重试。"})

        writer = threading.Thread(target=write_input, daemon=True)
        try:
            deadline = time.monotonic() + config.tradingagents_timeout_seconds
            writer.start()
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TradingAgentsError("TradingAgents 超过运行时限，未自动重试；已发送的调用可能消耗平台额度。")
                try:
                    item = messages.get(timeout=min(remaining, 1))
                except queue.Empty:
                    continue
                if item is None:
                    raise TradingAgentsError("TradingAgents 进程提前结束，已有结果保留，未自动重试。")
                if item.get("type") == "progress":
                    calls = item.get("model_calls")
                    if isinstance(calls, int) and not isinstance(calls, bool) and 0 <= calls <= config.tradingagents_max_model_calls:
                        progress(calls)
                elif item.get("type") == "result":
                    return item
                elif item.get("type") == "error":
                    raise TradingAgentsError(str(item.get("message") or "多智能体分析失败，未自动重试。")[:512])
        finally:
            if process.poll() is None:
                process.kill()
            process.wait()
            writer.join(timeout=2)
            reader.join(timeout=2)
            process.stdout.close()
            with _lock:
                _processes.pop(run_id, None)


def validate_result(result: dict, snapshot: dict) -> TradingAgentsReport:
    if result.get("version") != VERSION:
        raise TradingAgentsError("TradingAgents 安装版本不一致，请重新检查隔离安装。")
    report = TradingAgentsReport.model_validate(result.get("report"))
    if report.ticker != snapshot["ticker"] or report.analysis_date != snapshot["analysis_date"]:
        raise ValueError("analysis scope changed")
    allowed = {material["id"] for material in snapshot["materials"]}
    if any(identity not in allowed for identity in report.source_ids):
        raise ValueError("unknown research material")
    return report


def analyze_run(run_id: str, session_factory=SessionLocal) -> None:
    fingerprint = None
    try:
        with _lock, session_factory() as db:
            if _stopping:
                return
            claimed = db.query(TradingAgentsAnalysis).filter(TradingAgentsAnalysis.run_id == run_id, TradingAgentsAnalysis.status == "queued").update({"status": "running", "started_at": utc_now()}, synchronize_session=False)
            db.commit()
            if not claimed:
                return
            row = db.get(TradingAgentsAnalysis, run_id)
            snapshot, fingerprint = json.loads(row.input_json), row.input_hash
            config = configuration()
            if fingerprint != _input_hash(snapshot, config):
                raise TradingAgentsError("排队后配置发生变化，未调用模型；请确认配置后手动运行。")

        def progress(calls):
            with session_factory() as db:
                db.query(TradingAgentsAnalysis).filter(TradingAgentsAnalysis.run_id == run_id, TradingAgentsAnalysis.status == "running", TradingAgentsAnalysis.input_hash == fingerprint).update({"model_calls": calls, "message": f"多智能体分析中，已发起 {calls}/{config.tradingagents_max_model_calls} 次模型请求；不自动交易。"}, synchronize_session=False)
                db.commit()

        result = _run_isolated(run_id, snapshot, config, progress)
        report = validate_result(result, snapshot)
        usage = research_ai._usage({"usage": result.get("usage") or {}})
        calls = result.get("model_calls")
        if not isinstance(calls, int) or isinstance(calls, bool) or not 0 <= calls <= config.tradingagents_max_model_calls:
            raise ValueError("invalid model call count")
        with session_factory() as db:
            row = db.get(TradingAgentsAnalysis, run_id)
            if row and row.status == "running" and row.input_hash == fingerprint and not _stopping:
                row.result_json = json.dumps({"report": report.model_dump(), "model": row.model}, ensure_ascii=False)
                row.usage_json = json.dumps(usage)
                row.model_calls = calls
                row.status, row.result_at = "completed", utc_now()
                row.finished_at = row.result_at
                row.message = "官方多智能体报告已保存；这是研究意见，不是客观回测结果或交易指令。"
                db.commit()
    except Exception as exc:
        message = str(exc) if isinstance(exc, (TradingAgentsError, research_ai.AIUnavailable)) else "TradingAgents 分析异常，已有结果保留；未自动重试，已发送调用可能消耗平台额度。"
        logger.warning("TradingAgents run failed: %s (%s)", run_id, type(exc).__name__)
        with session_factory() as db:
            row = db.get(TradingAgentsAnalysis, run_id)
            if row and row.status == "running" and not _stopping:
                row.status, row.finished_at, row.message = "failed", utc_now(), message[:512]
                db.commit()
    finally:
        with _lock:
            _workers.pop(run_id, None)


def recover_analyses(db: Session) -> None:
    global _stopping
    with _lock:
        _stopping = False
        db.query(TradingAgentsAnalysis).filter(TradingAgentsAnalysis.status.in_(ACTIVE_STATUSES)).update({"status": "interrupted", "finished_at": utc_now(), "message": "服务重启导致任务中断；不自动恢复或重试，已发送调用可能消耗平台额度。"}, synchronize_session=False)
        db.commit()


def stop_analysis() -> None:
    global _stopping
    with _lock:
        _stopping = True
        for process in _processes.values():
            if process.poll() is None:
                process.kill()
        with SessionLocal() as db:
            db.query(TradingAgentsAnalysis).filter(TradingAgentsAnalysis.status.in_(ACTIVE_STATUSES)).update({"status": "interrupted", "finished_at": utc_now(), "message": "服务停止导致任务中断；不自动重试，已发送调用可能消耗平台额度。"}, synchronize_session=False)
            db.commit()
