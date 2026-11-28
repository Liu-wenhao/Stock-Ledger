from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta, timezone
import html
import ipaddress
import json
import re
import socket
import sys
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser


USER_AGENT = "StockLedgerResearch/1.0"
TV_HOSTS = {"cn.tradingview.com", "www.tradingview.com", "tradingview.com"}
SOCIAL_HOSTS = {"xueqiu.com", "reddit.com", "stocktwits.com", "news.ycombinator.com"}


class CollectionError(ValueError):
    pass


def fail_note(error: Exception) -> str:
    code = getattr(error, "code", None)
    messages = {
        "RATE_LIMITED": "公开搜索服务限流，未切换账号或自动重试。",
        "TIMEOUT": "公开来源访问超时，请稍后手动重试。",
        "PLATFORM_BLOCKED": "网站要求访问验证，已停止自动读取。",
        "NEED_LOGIN": "来源需要登录，首版不使用登录信息。",
    }
    if code in messages:
        return messages[code]
    if isinstance(error, CollectionError):
        return str(error)[:400]
    return "公开来源暂不可用，未使用付费或登录渠道。"


def public_search(query: str, limit: int = 8) -> list[dict]:
    from agent_reach.channels.web import WebChannel

    return WebChannel()._exa_search(query=query, limit=limit, timeout=20)


def social_url(url: str) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    return any(host == domain or host.endswith("." + domain) for domain in SOCIAL_HOSTS)


def search_item(item: dict) -> dict:
    url = str(item.get("url") or "")
    return {
        "source": f"Agent-Reach · {urlsplit(url).hostname or '公开网页'}",
        "title": item.get("title"), "url": url, "author": item.get("author"),
        "published_at": item.get("published_at"), "summary": str(item.get("text") or "")[:2000],
    }


def collect_news(inputs: dict) -> dict:
    before = (date.fromisoformat(inputs["through"]) + timedelta(days=1)).isoformat()
    query = f"{inputs['query']} 股票 stock news 公告 earnings after:{inputs['since']} before:{before}"
    items = [search_item(item) for item in public_search(query) if not social_url(str(item.get("url") or ""))]
    return {"status": "completed", "items": items, "note": "搜索摘要不等于事实核验；已知日期由账本按区间过滤，未提供日期的材料需人工核实。"}


def collect_social(inputs: dict, last30days_directory: str) -> dict:
    sys.path.insert(0, last30days_directory)
    from lib import hackernews, stocktwits

    original_request = hackernews.http.request

    def limited_request(method, url, **kwargs):
        kwargs.update(timeout=12, retries=0, max_429_retries=0)
        return original_request(method, url, **kwargs)

    hackernews.http.request = limited_request
    items, notes, successes, failures = [], [], 0, 0
    response = hackernews.search_hackernews(inputs["query"], inputs["since"], inputs["through"], depth="quick")
    hits = {str(hit.get("objectID")): hit for hit in response.get("hits", [])}
    for item in hackernews.parse_hackernews_response(response, query=inputs["query"]):
        hit = hits.get(str(item["id"]), {})
        stamp = hit.get("created_at_i")
        items.append({
            "source": "last30days · Hacker News", "title": item["title"], "url": item["hn_url"],
            "author": item.get("author"), "engagement": item.get("engagement"),
            "published_at": datetime.fromtimestamp(stamp, timezone.utc).isoformat() if stamp else item.get("date"),
            "summary": re.sub(r"<[^>]*>", "", html.unescape(str(hit.get("story_text") or "")))[:2000],
        })
    if response.get("error"):
        failures += 1
        notes.append("HN 公开接口暂不可用。")
    else:
        successes += 1
    ticker = inputs["symbol"].split(":")[-1]
    if inputs["market"] == "us" and re.fullmatch(r"[A-Z]{1,8}(?:\.[A-Z]{1,2})?", ticker):
        response = stocktwits.search_stocktwits(ticker, inputs["since"], inputs["through"], depth="quick")
        raw_posts = {str(post.get("id")): post for post in response.get("messages", [])}
        for item in stocktwits.parse_stocktwits_response(response):
            post = raw_posts.get(str(item["id"]), {})
            items.append({
                "source": "last30days · StockTwits", "title": item["title"], "url": item["url"],
                "author": item.get("author"), "published_at": post.get("created_at") or item.get("date"),
                "summary": item.get("snippet"), "content": str(post.get("body") or "")[:5000],
                "engagement": item.get("engagement"),
            })
        if response.get("error"):
            failures += 1
            notes.append("StockTwits 公开接口暂不可用，未绕过访问限制。")
        else:
            successes += 1
        notes.append("StockTwits 仅取最近一页，不能代表区间内全部舆情。")
    else:
        notes.append("该市场不使用美股 StockTwits 代码匹配。")
    try:
        before = (date.fromisoformat(inputs["through"]) + timedelta(days=1)).isoformat()
        query = f"{inputs['query']} (site:xueqiu.com OR site:reddit.com OR site:stocktwits.com) after:{inputs['since']} before:{before}"
        items.extend(search_item(item) for item in public_search(query) if social_url(str(item.get("url") or "")))
        successes += 1
    except Exception as error:
        failures += 1
        notes.append(fail_note(error))
    notes.append("雪球、Reddit 仅收集公开搜索索引；不代表完整帖子或评论，不生成情绪评分。")
    return {"status": "failed" if not successes and not items else "partial" if failures else "completed", "items": items, "note": " ".join(notes)}


def validate_company_url(url: str) -> str:
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.hostname not in TV_HOSTS or parts.username or parts.password or parts.port not in {None, 443} or parts.query or parts.fragment:
        raise CollectionError("仅允许 TradingView 公开公司页面。")
    if not re.fullmatch(r"/robots\.txt|/symbols/[A-Z0-9.-]+/(?:financials-overview/)?", parts.path):
        raise CollectionError("不读取行情接口、账户页面或未知路径。")
    addresses = socket.getaddrinfo(parts.hostname, 443, type=socket.SOCK_STREAM)
    if not addresses or any(not ipaddress.ip_address(address[4][0]).is_global for address in addresses):
        raise CollectionError("目标未解析为公共地址，已停止读取。")
    return url


def fetch_page(url: str, robots: RobotFileParser | None = None) -> tuple[str, str]:
    import requests

    with requests.Session() as session:
        session.trust_env = False
        for attempt in range(4):
            validate_company_url(url)
            if robots is not None and not robots.can_fetch(USER_AGENT, url):
                raise CollectionError("网站 robots.txt 不允许读取该页面，已停止请求。")
            with session.get(url, headers={"User-Agent": USER_AGENT}, timeout=(4, 10), allow_redirects=False, stream=True) as response:
                if response.status_code in {301, 302, 303, 307, 308}:
                    url = urljoin(url, response.headers.get("Location", ""))
                    continue
                if response.status_code != 200:
                    raise CollectionError(f"TradingView 返回 HTTP {response.status_code}，未绕过限制或自动重试。")
                if not url.endswith("/robots.txt") and "html" not in response.headers.get("Content-Type", "").lower():
                    raise CollectionError("网站未返回公开 HTML 页面。")
                chunks, size = [], 0
                for chunk in response.iter_content(32_768):
                    size += len(chunk)
                    if size > 3_000_000:
                        raise CollectionError("公开页面超过大小限制，已停止读取。")
                    chunks.append(chunk)
                body = b"".join(chunks).decode("utf-8", errors="replace")
                if any(marker in body[:5000].lower() for marker in ("<title>just a moment", "<title>access denied", "cf-chl-")):
                    raise CollectionError("网站返回访问验证页面，已停止读取。")
                return body, url
    raise CollectionError("页面重定向过多，已停止读取。")


def extract_company(markup: str, url: str, *, financials: bool = False) -> dict | None:
    from scrapling import Selector

    page = Selector(markup, url=url)
    title = str(page.css("h1::text").get() or page.css("title::text").get() or "").strip()
    description = str(page.css("meta[name='description']::attr(content)").get() or "").strip()
    if not title or any(marker in title.casefold() for marker in ("page not found", "页面未找到", "captcha", "access denied", "just a moment")):
        return None
    fields = []
    if not financials and description:
        fields.append({"label": "公开页面简介", "value": description})
    visible_rows = page.xpath("//main//table//tr[not(ancestor-or-self::*[@hidden or @aria-hidden='true' or contains(translate(@style, ' ', ''), 'display:none')])]")
    for row in visible_rows[:25]:
        cells = [str(cell.get_all_text(separator=" ", strip=True)) for cell in row.css("th, td")]
        if len(cells) >= 2:
            fields.append({"label": cells[0][:80], "value": " | ".join(cells[1:])[:1200]})
    if financials and not fields:
        return None
    if not fields:
        return None
    return {
        "source": "TradingView · Scrapling", "title": title, "url": url, "fields": fields,
        "summary": "公开财务表格摘录，数值与期间保留页面原文。" if financials else description,
    }


def collect_company(inputs: dict) -> dict:
    url = inputs.get("company_url")
    if not url:
        raise CollectionError("该标的没有可确认的 TradingView 公司页面。")
    robots_url = urljoin(url, "/robots.txt")
    rules, landed = fetch_page(robots_url)
    robots = RobotFileParser(landed)
    robots.parse(rules.splitlines())
    items, notes = [], []
    for target, financials in ((url, False), (url + "financials-overview/", True)):
        if not robots.can_fetch(USER_AGENT, target):
            notes.append("网站 robots.txt 不允许读取该公开页面，已跳过。")
            continue
        try:
            body, landed = fetch_page(target, robots=robots)
            if not robots.can_fetch(USER_AGENT, landed):
                notes.append("重定向目标不允许自动读取，未提取内容。")
                continue
            item = extract_company(body, landed, financials=financials)
            if item:
                items.append(item)
            else:
                notes.append("静态页面没有可读取的财务表格。" if financials else "静态页面没有可确认的公司简介。")
        except Exception as error:
            notes.append(fail_note(error))
    notes.append("只提取已展示的静态资料；不访问隐藏 API，不处理登录或验证码，不替换行情数据库。")
    return {"status": "failed" if not items else "partial" if len(items) < 2 else "completed", "items": items, "note": " ".join(notes)}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("source", choices=("news", "social", "company"))
    parser.add_argument("last30days_directory")
    args = parser.parse_args()
    try:
        inputs = json.loads(sys.stdin.buffer.read(8192).decode("utf-8"))
        if args.source == "news":
            result = collect_news(inputs)
        elif args.source == "social":
            result = collect_social(inputs, args.last30days_directory)
        else:
            result = collect_company(inputs)
    except Exception as error:
        result = {"status": "failed", "items": [], "note": fail_note(error)}
    sys.stdout.write(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
