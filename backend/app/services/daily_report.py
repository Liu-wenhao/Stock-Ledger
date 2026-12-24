"""Cross-market morning report from current holdings and local bar math.

Prices and indicators are computed here. The chat model writes the narrative
and must leave any missing number as 待核验.
"""

from __future__ import annotations

import json
import logging
import re
import threading
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models.entities import DailyReport
from app.services.signals import LEVERAGE, _load_bars, _measure, wilder_atr

logger = logging.getLogger(__name__)

SHANGHAI = ZoneInfo("Asia/Shanghai")
REPORT_AT = time(8, 0)
RETRY_AFTER_FAILURE = timedelta(minutes=30)
YEAR_BARS = 200
NEAR_LOW = 1.03
EMPTY_MARKDOWN = "三个市场当前都没有股票持仓。"
NO_KEY_MESSAGE = "还没填写报告模型密钥。在后端环境变量 REPORT_AI_API_KEY 中填写后，可重新生成。"
MARKETS = (
    ("us", "美股", "USD"),
    ("hk", "港股", "HKD"),
    ("cn", "A股", "CNY"),
)
_LEVERAGE_WORDS = ("2X", "3X", "2倍", "两倍", "三倍", "杠杆")
_SECTION = {
    "us": "2. 美股持仓量化矩阵与诊断",
    "hk": "3. 港股持仓跨市场追踪",
    "cn": "4. A股持仓与 ETF 结构",
}

_stop = threading.Event()
_thread: threading.Thread | None = None
_run_lock = threading.Lock()
_last_attempt: datetime | None = None


class ReportBusy(RuntimeError):
    pass


def report_clock(now: datetime | None = None) -> datetime:
    current = now or datetime.now(SHANGHAI)
    if current.tzinfo is None:
        return current.replace(tzinfo=SHANGHAI)
    return current.astimezone(SHANGHAI)


def is_due(now: datetime, status: str | None) -> bool:
    """After 08:00 Shanghai, run until today's report has succeeded."""
    local = report_clock(now)
    if local.timetz().replace(tzinfo=None) < REPORT_AT:
        return False
    return status != "ok"


def _num(value, digits: int):
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number:
        return None
    return round(number, digits)


def _ticker(symbol: str) -> str:
    return (symbol or "").split(":")[-1]


def is_leveraged(symbol: str, name: str | None) -> bool:
    ticker = _ticker(symbol).split(".")[0].upper()
    if ticker in LEVERAGE:
        return True
    text = f"{name or ''} {ticker}".upper()
    return any(word.upper() in text for word in _LEVERAGE_WORDS)


def measure_position(bars: list[dict] | None, last) -> dict:
    """Local indicators. Anything that cannot be computed stays None."""
    series = list(bars or [])
    price = _num(last, 6)
    stats = None
    if len(series) >= 21:
        try:
            stats = _measure(series, price)
        except Exception:
            logger.exception("report measure failed")
            stats = None
    atr = None
    if series:
        try:
            values = wilder_atr(series, 14)
            atr = values[-1] if values else None
        except Exception:
            logger.exception("report atr failed")
    if price is None and stats is not None:
        price = _num(stats.get("price"), 6)
    ma20 = None if stats is None else stats.get("ma20")
    year = series[-252:] if len(series) >= YEAR_BARS else []
    high_52 = max((bar.get("h") for bar in year if bar.get("h") is not None), default=None)
    low_52 = min((bar.get("l") for bar in year if bar.get("l") is not None), default=None)
    deviation = None
    if price is not None and ma20 and atr:
        deviation = (price - ma20) / atr
    bandwidth = None if stats is None else stats.get("bandwidth")
    near_low = None
    broken_low = None
    if price is not None and low_52 is not None:
        broken_low = price <= low_52
        near_low = price <= low_52 * NEAR_LOW
    vol = None if stats is None else stats.get("vol")
    if not vol and price and atr:
        vol = atr / price
    return {
        "last": _num(price, 4),
        "turnover": None if stats is None else _num(stats.get("turnover"), 0),
        "ma20": _num(ma20, 4),
        "ma20_atr": _num(deviation, 2),
        "bandwidth": None if bandwidth is None else _num(bandwidth * 100, 1),
        "anchor_vwap": None if stats is None else _num(stats.get("anchor_vwap"), 4),
        "illiq": None if stats is None else _num(stats.get("illiq"), 3),
        "atr": _num(atr, 4),
        "stop": _num(price - 2.2 * atr, 4) if price is not None and atr else None,
        "ma20_buffer": _num(ma20 - 0.3 * atr, 4) if ma20 is not None and atr else None,
        "above_ma20": None if price is None or ma20 is None else bool(price > ma20),
        "high_52w": _num(high_52, 4),
        "low_52w": _num(low_52, 4),
        "near_low": near_low,
        "broken_low": broken_low,
        "vol": _num(vol, 6),
    }


def build_market_book(market: str, label: str, currency: str, holdings: list[dict], bars_by_symbol: dict) -> dict:
    names = []
    for row in holdings:
        symbol = str(row.get("symbol") or "")
        if not symbol:
            continue
        measured = measure_position(bars_by_symbol.get(symbol), row.get("last_price"))
        asset = "bond" if row.get("asset_class") == "bond" else "stock"
        names.append(
            {
                "symbol": symbol,
                "ticker": _ticker(symbol),
                "name": row.get("name"),
                "asset_class": asset,
                "market_value": _num(row.get("market_value"), 2),
                "day_change_percent": _num(row.get("day_change_percent"), 2),
                "leveraged": is_leveraged(symbol, row.get("name")),
                **measured,
            }
        )
    stocks = [item for item in names if item["asset_class"] != "bond" and item.get("vol")]
    inv = [1 / item["vol"] for item in stocks]
    total = sum(inv)
    for item in names:
        item["rp_weight"] = None
    if total > 0:
        for item, weight in zip(stocks, inv):
            item["rp_weight"] = round(weight / total * 100, 1)
    for item in names:
        item.pop("vol", None)
    measured_width = [item["above_ma20"] for item in names if item["asset_class"] != "bond" and item["above_ma20"] is not None]
    width = round(sum(1 for flag in measured_width if flag) / len(measured_width) * 100, 1) if measured_width else None
    stocks_only = [item for item in names if item["asset_class"] != "bond"]
    return {
        "market": market,
        "label": label,
        "currency": currency,
        "stock_count": len(stocks_only),
        "ma20_width": width,
        "bonds": [item["ticker"] for item in names if item["asset_class"] == "bond"],
        "leveraged": [item["ticker"] for item in names if item["leveraged"]],
        "names": names,
    }


def label_advice(markdown: str, snapshot: dict) -> str:
    """Show each holding's name next to its ticker in the action section."""
    if not markdown:
        return markdown
    labels = []
    for book in snapshot.get("markets") or []:
        for item in book.get("names") or []:
            ticker = str(item.get("ticker") or "").strip()
            name = str(item.get("name") or "").strip()
            if ticker and name and name.upper() != ticker.upper():
                labels.append((ticker, name))
    labels.sort(key=lambda pair: len(pair[0]), reverse=True)
    if not labels:
        return markdown
    lines = markdown.splitlines()
    start = None
    end = len(lines)
    for index, line in enumerate(lines):
        if start is None and line.startswith("### ") and "今日操作建议" in line:
            start = index + 1
            continue
        if start is not None and line.startswith("### "):
            end = index
            break
    if start is None:
        return markdown
    rewritten = []
    for line in lines[start:end]:
        for ticker, name in labels:
            shown = f"{name}（{ticker}）"
            if shown in line or f"{name}({ticker})" in line:
                continue
            line = re.sub(
                rf"(?<![A-Za-z0-9]){re.escape(ticker)}(?![A-Za-z0-9])",
                shown,
                line,
            )
        rewritten.append(line)
    return "\n".join([*lines[:start], *rewritten, *lines[end:]])


def has_stocks(snapshot: dict) -> bool:
    return any(book.get("stock_count") for book in snapshot.get("markets") or [])


def collect_snapshot(db: Session, portfolio_id: int = 1, now: datetime | None = None) -> dict:
    from app.services.ledger import compute_holdings
    from app.services.market_scope import apply_market, clear_market
    from app.services.signals import _fetch_us10y

    books = []
    for market, label, currency in MARKETS:
        token = apply_market(market)
        try:
            data = compute_holdings(db, portfolio_id, include_closed=False)
            holdings = [
                item
                for item in data.get("items") or []
                if not item.get("closed") and _num(item.get("quantity"), 6) and _num(item.get("quantity"), 6) > 0
            ]
            bars_by_symbol = {}
            for item in holdings:
                symbol = item.get("symbol")
                try:
                    bars_by_symbol[symbol] = _load_bars(symbol, full_market=True, db=db, fetch_missing=False)
                except Exception:
                    logger.exception("report bars failed for %s", symbol)
                    bars_by_symbol[symbol] = []
            books.append(build_market_book(market, label, currency, holdings, bars_by_symbol))
        finally:
            clear_market(token)
    us10y = None
    try:
        us10y = _fetch_us10y(db)
    except Exception:
        logger.exception("report us10y failed")
    return {
        "as_of": report_clock(now).date().isoformat(),
        "us10y": _num(us10y, 2),
        "markets": books,
    }


def render_prompt(snapshot: dict) -> str:
    leveraged = [
        f"{book['label']} {ticker}"
        for book in snapshot["markets"]
        for ticker in book.get("leveraged") or []
    ]
    leverage_rule = (
        "快照里的杠杆产品：" + "、".join(leveraged) + "。这些标的必须单独写每日杠杆重置的路径损耗、跨币种和跨交易时段跳空。"
        "只能用快照中真实持有的标的作锚，没有原股就不要编造。"
        if leveraged
        else "快照里没有杠杆产品，不要写 07709 或任何未持有标的的杠杆提示。"
    )
    return f"""你是一位机构级量化投资组合经理，负责把下面这份本地快照写成当日收盘复盘。

【核心纪律】
1. 全程使用专业、精炼的中文，直接进入正文，不要寒暄。
2. 股价、涨跌幅、成交额、均线、波动率、止损、权重、52 周高低点只能使用快照里的数字。缺失字段必须写“待核验”，禁止编造、估算或改写。
3. 本次没有联网搜索。宏观只使用快照里的 us10y；政策、新闻、公告若快照没有给出，一律写“待核验”，禁止编造事件或用别的收益率替换 us10y。us10y 为空时，美债收益率也写“待核验”。
4. 只讨论快照中的持仓。某个市场 stock_count 为 0 时，对应小节只写“当前无股票持仓”。
5. 债券在 bonds 里点名市值即可，不进入量化表格，也不参与逆波动率权重。rp_weight 已按各市场单独归一，不要把不同货币混成一个权重。
6. ma20_width 是该市场股票里收盘站上自身 MA20 的比例。near_low 或 broken_low 为 true 时，在摘要和风控清单里用粗体提示逼近或跌破 52 周低点。
7. {leverage_rule}
8. 止损用快照的 stop（现价 − 2.2×ATR），趋势缓冲用 ma20_buffer（MA20 − 0.3×ATR）。ILLIQ 偏高的标的提示必须使用限价单。

【固定结构】
### 今日操作建议
这是给今天交易时段用的动作，放在全文最前。按美股、港股、A股各写 2-4 条，每条一行，格式为「名称（代码）：动作 — 条件」。名称必须用快照里的 name，不要只写代码；name 为空时才只写代码。动作只允许：持有、观望、只许限价、不新开、减仓观察。条件只能引用快照里的现价、stop、ma20_buffer、ILLIQ、near_low、broken_low 或杠杆属性。不要写快照之外的目标价。没有需要动作的市场写「无持仓，今天不操作」。ILLIQ 偏高或杠杆产品必须写成只许限价。逼近或跌破 52 周低点的标的用粗体标出。

### 执行摘要（{snapshot['as_of']}）
用 2-3 句话概括三个市场的核心矛盾、领涨领跌，以及各市场有数据时的 MA20 宽度。

### 1. 宏观、流动性与估值 / ERP 格局
要点列出美债利率、政策与流动性预期，以及对持仓估值的边际影响。

### 2. 美股持仓量化矩阵与诊断
有股票时输出表格：标的 | 现价 | 1D涨跌 | ILLIQ | MA20偏离 | BBW | 2.2xATR止损 | 核心状态。随后点评异动最大的几只。

### 3. 港股持仓跨市场追踪
对照快照中的港股持仓。没有股票就只写当前无股票持仓。

### 4. A股持仓与 ETF 结构
有股票时按持仓点评强弱，可用简表。没有股票就只写当前无股票持仓。

### 5. 执行与风控清单
给出 3-4 条可执行的明日纪律：限价单、触及或逼近 2.2×ATR 止损、杠杆仓位。没有对应持仓就不要硬写。

快照 JSON：
{json.dumps(snapshot, ensure_ascii=False, indent=2)}
"""


def report_chat_url(base: str) -> str:
    root = (base or "").strip().rstrip("/")
    if root.endswith("/chat/completions"):
        return root
    if root.endswith("/v1"):
        return root + "/chat/completions"
    return root + "/v1/chat/completions"


def _chat_text(payload: dict) -> str:
    choices = payload.get("choices") or []
    choice = choices[0] if choices and isinstance(choices[0], dict) else {}
    content = (choice.get("message") or {}).get("content") or ""
    if isinstance(content, list):
        content = "".join(part.get("text", "") if isinstance(part, dict) else str(part) for part in content)
    text = str(content).strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[-1]
        if text.endswith("```"):
            text = text[: text.rfind("```")].strip()
    if not text:
        raise RuntimeError("模型没有返回正文")
    return text


def call_report_model(prompt: str) -> str:
    settings = get_settings()
    key = settings.report_ai_api_key.get_secret_value().strip()
    if not key:
        raise RuntimeError(NO_KEY_MESSAGE)
    model = settings.report_ai_model.strip() or "gpt-6.3-astra"
    url = report_chat_url(settings.report_ai_base_url)
    body = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.2,
        "max_completion_tokens": 8192,
    }
    timeout = settings.report_ai_timeout_seconds
    with httpx.Client(timeout=timeout) as client:
        response = client.post(
            url,
            headers={"Authorization": f"Bearer {key}", "Accept": "application/json"},
            json=body,
        )
    if response.status_code >= 400:
        raise RuntimeError(f"报告模型请求失败（{response.status_code}）")
    return _chat_text(response.json())


def _save(db: Session, day, *, status: str, markdown: str | None, snapshot: dict | None, message: str | None, model: str | None) -> DailyReport:
    row = db.query(DailyReport).filter(DailyReport.report_date == day).one_or_none()
    if row is None:
        row = DailyReport(report_date=day, status=status)
        db.add(row)
    row.status = status
    row.markdown = markdown
    row.snapshot_json = None if snapshot is None else json.dumps(snapshot, ensure_ascii=False)
    row.message = (message or "")[:512] or None
    row.model = model
    row.generated_at = report_clock().replace(tzinfo=None)
    db.commit()
    db.refresh(row)
    return row


def run_daily_report(db: Session, *, force: bool = False, now: datetime | None = None, portfolio_id: int = 1) -> DailyReport:
    local = report_clock(now)
    day = local.date()
    existing = db.query(DailyReport).filter(DailyReport.report_date == day).one_or_none()
    if not force and not is_due(local, None if existing is None else existing.status):
        return existing
    if not _run_lock.acquire(blocking=False):
        raise ReportBusy("报告正在生成")
    try:
        snapshot = collect_snapshot(db, portfolio_id, now=local)
        if not has_stocks(snapshot):
            return _save(db, day, status="ok", markdown=EMPTY_MARKDOWN, snapshot=snapshot, message=None, model=None)
        settings = get_settings()
        model = settings.report_ai_model.strip() or "gpt-6.3-astra"
        if not settings.report_ai_api_key.get_secret_value().strip():
            return _save(db, day, status="failed", markdown=None, snapshot=snapshot, message=NO_KEY_MESSAGE, model=model)
        try:
            markdown = label_advice(call_report_model(render_prompt(snapshot)), snapshot)
        except Exception as exc:
            logger.exception("daily report generation failed")
            return _save(db, day, status="failed", markdown=None, snapshot=snapshot, message=str(exc), model=model)
        return _save(db, day, status="ok", markdown=markdown, snapshot=snapshot, message=None, model=model)
    finally:
        _run_lock.release()


def list_reports(db: Session) -> list[DailyReport]:
    return db.query(DailyReport).order_by(DailyReport.report_date.desc()).all()


def find_report(db: Session, day) -> DailyReport | None:
    return db.query(DailyReport).filter(DailyReport.report_date == day).one_or_none()


def _wait_seconds(now: datetime, status: str | None) -> float:
    local = report_clock(now)
    opening = local.replace(hour=8, minute=0, second=0, microsecond=0)
    if local >= opening and status != "ok":
        if status == "failed" and _last_attempt is not None:
            retry_at = _last_attempt + RETRY_AFTER_FAILURE
            if local < retry_at:
                return (retry_at - local).total_seconds()
        return 0
    target = opening if local < opening else opening + timedelta(days=1)
    return max((target - local).total_seconds(), 0)


def _loop() -> None:
    global _last_attempt
    from app.core.database import SessionLocal

    while not _stop.is_set():
        db = SessionLocal()
        try:
            now = report_clock()
            row = find_report(db, now.date())
            wait = _wait_seconds(now, None if row is None else row.status)
            if wait > 0:
                if _stop.wait(min(wait, 60)):
                    return
                continue
            run_daily_report(db, now=now)
            _last_attempt = report_clock()
        except ReportBusy:
            if _stop.wait(30):
                return
        except Exception:
            logger.exception("daily report loop failed")
            if _stop.wait(RETRY_AFTER_FAILURE.total_seconds()):
                return
        finally:
            db.close()


def start_daily_report() -> None:
    global _thread
    if _thread and _thread.is_alive():
        return
    _stop.clear()
    _thread = threading.Thread(target=_loop, daemon=True, name="daily-report")
    _thread.start()
    logger.warning("daily report scheduler started")


def stop_daily_report() -> None:
    _stop.set()
