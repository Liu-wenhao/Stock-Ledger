from datetime import date, datetime, timedelta
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api import research as research_api
from app.core.auth import SESSION_COOKIE, csrf_token, token_hash
from app.core.auth_middleware import AuthenticationMiddleware
from app.core.database import get_db
from app.main import MarketScopeMiddleware
from app.models.entities import AuthSession, AuthUser, Portfolio, ResearchAnalysis, ResearchRun, SymbolMeta, Trade, TradingAgentsAnalysis
from app.schemas.research import ResearchRequest, ResearchRunDetail
from app.services import research


def ready_sources():
    return [{"key": key, **config, "available": True} for key, config in research.SOURCES.items()]


class ResearchTest(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        for model in (Portfolio, Trade, SymbolMeta, ResearchRun, ResearchAnalysis, TradingAgentsAnalysis, AuthUser, AuthSession):
            model.__table__.create(self.engine)
        self.sessions = sessionmaker(bind=self.engine)
        self.db = self.sessions()
        self.db.add_all([Portfolio(id=1, name="Synthetic US book"), Portfolio(id=2, name="Synthetic other book")])
        self.db.add_all([
            Trade(portfolio_id=1, symbol="NASDAQ:RKLB", side="Buy", qty=10, fill_price=20, closing_time=datetime(2026, 10, 1, 22)),
            Trade(portfolio_id=1, symbol="NASDAQ:XE", side="Buy", qty=2, fill_price=15, closing_time=datetime(2026, 10, 1, 22)),
            Trade(portfolio_id=1, symbol="NASDAQ:XE", side="Sell", qty=2, fill_price=16, closing_time=datetime(2026, 10, 2, 22)),
            Trade(portfolio_id=1, symbol="SSE:512890", side="Buy", qty=100, fill_price=1, closing_time=datetime(2026, 10, 1, 10)),
            Trade(portfolio_id=2, symbol="AMEX:GLD", side="Buy", qty=2, fill_price=100, closing_time=datetime(2026, 10, 1, 22)),
            SymbolMeta(symbol="NASDAQ:RKLB", yahoo_symbol="RKLB", name="Rocket Lab"),
        ])
        self.db.commit()
        self.dispatch = patch.object(research, "_dispatch")
        self.dispatch_mock = self.dispatch.start()
        self.available = patch.object(research, "source_options", ready_sources)
        self.available.start()
        self.stopping = patch.object(research, "_stopping", False)
        self.stopping.start()

    def tearDown(self):
        self.stopping.stop()
        self.available.stop()
        self.dispatch.stop()
        self.db.close()
        self.engine.dispose()

    def start(self, symbol="NASDAQ:RKLB", sources=None, market="us", portfolio_id=1, **kwargs):
        return research.start_run(self.db, ResearchRequest(symbol=symbol, sources=sources or ["news", "social", "company"], **kwargs), portfolio_id, market)

    def test_options_read_only_and_scope_includes_closed_etf(self):
        with patch.object(research, "collect_source", side_effect=AssertionError("no network on reads")):
            result = research.options(self.db, 1, "us")
            symbols = {item["symbol"]: item for item in result["symbols"]}
            self.assertEqual(set(symbols), {"NASDAQ:RKLB", "NASDAQ:XE"})
            self.assertEqual(symbols["NASDAQ:RKLB"]["name"], "Rocket Lab")
            self.assertFalse(symbols["NASDAQ:RKLB"]["closed"])
            self.assertTrue(symbols["NASDAQ:XE"]["closed"])
            self.assertEqual(research.list_runs(self.db, 1, "us", None), [])
        self.assertEqual(self.db.query(ResearchRun).count(), 0)
        self.dispatch_mock.assert_not_called()

    def test_start_queues_without_collecting_on_request_thread(self):
        with patch.object(self.db, "rollback", wraps=self.db.rollback) as rollback, patch.object(research, "collect_source", side_effect=AssertionError("must not collect inline")):
            result = self.start()
        rollback.assert_called_once()
        self.assertEqual(result["status"], "queued")
        self.assertEqual(result["materials"], [])
        self.dispatch_mock.assert_called_once_with(result["id"])
        ResearchRunDetail.model_validate(result)

    def test_repeated_active_conditions_reuse_one_job(self):
        first = self.start(sources=["company", "news"], keywords="earnings")
        second = self.start(sources=["news", "company"], keywords="earnings")
        self.assertEqual(first["id"], second["id"])
        self.assertTrue(second["reused"])
        self.assertEqual(self.db.query(ResearchRun).count(), 1)
        self.dispatch_mock.assert_called_once()

    def test_wrong_market_portfolio_and_unheld_symbols_rejected(self):
        for symbol, market, portfolio_id in (("NASDAQ:RKLB", "cn", 1), ("AMEX:GLD", "us", 1), ("NASDAQ:RKLB", "us", 2), ("NASDAQ:RKLB", "us", 999)):
            with self.subTest(symbol=symbol, market=market, portfolio_id=portfolio_id), self.assertRaises(ValueError):
                self.start(symbol=symbol, market=market, portfolio_id=portfolio_id)
        self.dispatch_mock.assert_not_called()

    def test_max_two_active_jobs(self):
        self.start(symbol="NASDAQ:RKLB")
        self.start(symbol="NASDAQ:XE")
        with self.assertRaises(research.ResearchBusy):
            self.start(symbol="SSE:512890", market="cn")

    def test_missing_dependency_does_not_queue_or_install(self):
        with patch.object(research, "source_options", lambda: [{**source, "available": False} for source in ready_sources()]):
            with self.assertRaises(ValueError):
                self.start()
        self.assertEqual(self.db.query(ResearchRun).count(), 0)

    def test_worker_uses_explicit_scope_and_saves_partial_results(self):
        queued = self.start(sources=["news", "company"])
        seen = []

        def collect(source, inputs):
            seen.append((source, inputs))
            if source == "company":
                return {"status": "failed", "note": "Synthetic website block", "items": []}
            return {"status": "completed", "note": "Synthetic public result", "items": [{"title": "Synthetic launch", "url": "https://example.com/story", "published_at": inputs["through"]}]}

        with patch.object(research, "collect_source", side_effect=collect):
            research.collect_run(queued["id"], self.sessions)
        self.db.expire_all()
        row = research.find_run(self.db, queued["id"], 1, "us")
        result = research.run_payload(row, detail=True)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(len(result["materials"]), 1)
        self.assertEqual(result["materials"][0]["date_precision"], "date")
        self.assertEqual([entry["status"] for entry in result["source_results"]], ["completed", "failed"])
        self.assertEqual(seen[0][1]["market"], "us")
        self.assertEqual(seen[0][1]["symbol"], "NASDAQ:RKLB")
        self.assertNotIn("qty", seen[0][1])
        ResearchRunDetail.model_validate(result)
        self.assertIsNone(research.find_run(self.db, queued["id"], 1, "cn"))
        self.assertIsNone(research.find_run(self.db, queued["id"], 2, "us"))

    def test_failed_run_does_not_delete_completed_history(self):
        first = self.start(sources=["news"])
        with patch.object(research, "collect_source", return_value={"status": "completed", "items": [{"title": "Saved evidence"}], "note": ""}):
            research.collect_run(first["id"], self.sessions)
        self.db.expire_all()
        second = self.start(sources=["news"])
        with patch.object(research, "collect_source", side_effect=TimeoutError):
            research.collect_run(second["id"], self.sessions)
        self.db.expire_all()
        self.assertEqual(self.db.get(ResearchRun, second["id"]).status, "failed")
        self.assertEqual(research.run_payload(self.db.get(ResearchRun, first["id"]), detail=True)["materials"][0]["title"], "Saved evidence")

    def test_recovery_marks_pending_runs_interrupted_without_dispatch(self):
        queued = self.start()
        self.dispatch_mock.reset_mock()
        research.recover_runs(self.db)
        result = research.run_payload(self.db.get(ResearchRun, queued["id"]), detail=True)
        self.assertEqual(result["status"], "interrupted")
        self.assertTrue(all(entry["status"] == "failed" for entry in result["source_results"]))
        self.dispatch_mock.assert_not_called()

    def test_material_dates_dedup_and_unsafe_links(self):
        result = research.normalize_materials([
            {"title": "One", "url": "https://example.com/story?utm_source=one", "published_at": "2026-11-20T20:00:00-05:00"},
            {"title": "Duplicate", "url": "https://example.com/story?utm_source=two", "published_at": "2026-11-21"},
            {"title": "Old", "published_at": "2026-01-01"},
            {"title": "Future", "published_at": "2027-01-01"},
            {"title": "Unknown date", "url": "javascript:alert(1)", "engagement": {"likes": float("nan"), "comments": 2}},
        ], "news", date(2026, 11, 1), date(2026, 11, 22))
        self.assertEqual([item["title"] for item in result], ["One", "Unknown date"])
        self.assertEqual(result[0]["published_at"], "2026-11-21T01:00:00+00:00")
        self.assertEqual(result[1]["date_precision"], "unknown")
        self.assertIsNone(result[1]["published_at"])
        self.assertIsNone(result[1]["url"])
        self.assertEqual(result[1]["engagement"], {"comments": 2})
        company = research.normalize_materials([{"title": "Current profile", "fields": [{"label": "Sector", "value": "Technology"}]}], "company", date(2026, 11, 1), date(2026, 11, 22))[0]
        self.assertIsNone(company["published_at"])
        self.assertEqual(company["fields"][0]["value"], "Technology")

    def test_request_does_not_accept_keys_models_urls_or_commands(self):
        for field in ("api_key", "model", "url", "command"):
            with self.subTest(field=field), self.assertRaises(ValidationError):
                ResearchRequest(symbol="NASDAQ:RKLB", **{field: "synthetic-unused"})
        with self.assertRaises(ValidationError):
            ResearchRequest(symbol="NASDAQ:RKLB", days=365)
        with self.assertRaises(ValidationError):
            ResearchRequest(symbol="NASDAQ:RKLB", keywords="one\x00two")

    def test_clean_environment_never_inherits_keys_or_user_profile(self):
        with patch.dict(os.environ, {"OPENAI_API_KEY": "synthetic", "TAURIC_API_KEY": "synthetic", "NEWS_INGEST_TOKEN": "synthetic", "USERPROFILE": "C:/synthetic/private", "PATH": "C:/synthetic/tools"}, clear=True):
            environment = research.clean_environment(Path("C:/synthetic/research"))
        self.assertNotIn("OPENAI_API_KEY", environment)
        self.assertNotIn("TAURIC_API_KEY", environment)
        self.assertNotIn("NEWS_INGEST_TOKEN", environment)
        self.assertEqual(environment["LAST30DAYS_CONFIG_DIR"], "")
        self.assertEqual(environment["LAST30DAYS_SKIP_KEYCHAIN"], "1")
        self.assertNotIn("private", environment["USERPROFILE"])
        self.assertNotEqual(environment["PATH"], "C:/synthetic/tools")

    def test_safe_links_and_tradingview_routes(self):
        for url in ("https://user:password@example.com/", "http://127.0.0.1/x", "http://localhost/x", "http://private.internal/x", "http://[::1]/x", "https://example.com:8000/x", "file:///etc/passwd"):
            with self.subTest(url=url):
                self.assertIsNone(research.safe_link(url))
        self.assertEqual(research.company_url("NASDAQ:SSG"), "https://cn.tradingview.com/symbols/AMEX-SSG/")
        self.assertEqual(research.company_url("NASDAQ:XE"), "https://cn.tradingview.com/symbols/NASDAQ-XE/")
        self.assertEqual(research.company_url("SSE:512890"), "https://cn.tradingview.com/symbols/SSE-512890/")
        self.assertIsNone(research.company_url("NASDAQ:../../login"))

    def client(self, *, authenticated=True):
        api = FastAPI()
        api.add_middleware(MarketScopeMiddleware)
        api.add_middleware(AuthenticationMiddleware, session_factory=self.sessions)
        api.include_router(research_api.router)

        def database():
            with self.sessions() as db:
                yield db

        api.dependency_overrides[get_db] = database
        client = TestClient(api)
        if authenticated:
            token = "a" * 43
            self.db.add(AuthUser(id=1, username="synthetic-user", password_hash="unused"))
            self.db.add(AuthSession(token_hash=token_hash(token), user_id=1, created_at=research.utc_now(), expires_at=research.utc_now() + timedelta(hours=1)))
            self.db.commit()
            client.cookies.set(SESSION_COOKIE, token)
            client.headers["X-CSRF-Token"] = csrf_token(token)
        return client

    def test_api_anonymous_and_missing_csrf_are_blocked(self):
        with self.client(authenticated=False) as client:
            for method, path in (("GET", "/api/research/options"), ("GET", "/api/research/runs"), ("POST", "/api/research/runs")):
                self.assertEqual(client.request(method, path).status_code, 401)
        with self.client() as client:
            client.headers.pop("X-CSRF-Token")
            self.assertEqual(client.post("/api/research/runs", json={"symbol": "NASDAQ:RKLB"}).status_code, 403)
        self.dispatch_mock.assert_not_called()

    def test_api_reads_do_not_collect_and_start_returns_202(self):
        with self.client() as client, patch.object(research, "collect_source", side_effect=AssertionError("no inline network")):
            response = client.get("/api/research/options?market=us")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers["cache-control"], "no-store")
            self.assertEqual(client.get("/api/research/runs?market=us").json(), [])
            started = time.monotonic()
            response = client.post("/api/research/runs?market=us", json={"symbol": "NASDAQ:RKLB", "sources": ["news"]})
            self.assertEqual(response.status_code, 202)
            self.assertLess(time.monotonic() - started, 1)
            run_id = response.json()["id"]
            self.assertEqual(client.get(f"/api/research/runs/{run_id}?market=us").json()["status"], "queued")
            self.assertEqual(client.get(f"/api/research/runs/{run_id}?market=cn").status_code, 404)
            self.assertEqual(client.get(f"/api/research/runs/{run_id}?portfolio_id=2").status_code, 404)
        self.dispatch_mock.assert_called_once()


class ResearchProcessTest(unittest.TestCase):
    def test_output_is_bounded_and_arguments_are_not_shell_commands(self):
        captured = {}

        class FakeProcess:
            def __init__(self, argv, **kwargs):
                captured.update(argv=argv, **kwargs)
                kwargs["stdout"].write(b"x" * 512_001)

            def communicate(self, **kwargs):
                captured["input"] = json.loads(kwargs["input"])

        with tempfile.TemporaryDirectory() as directory, patch.object(research, "tools_dir", return_value=Path(directory)), patch.object(research, "_stopping", False), patch.object(research.subprocess, "Popen", FakeProcess):
            result = research.collect_source("news", {"query": "synthetic & not-a-command"})
        self.assertEqual(result["status"], "failed")
        self.assertIsInstance(captured["argv"], list)
        self.assertNotIn("shell", captured)
        self.assertNotIn("synthetic & not-a-command", captured["argv"])
        self.assertEqual(captured["input"]["query"], "synthetic & not-a-command")
        self.assertEqual(len(research._processes), 0)

    def test_timeout_kills_process_without_retrying_provider(self):
        killed = []

        class FakeProcess:
            def __init__(self, argv, **kwargs):
                self.waiting = True

            def communicate(self, **kwargs):
                if self.waiting:
                    self.waiting = False
                    raise subprocess.TimeoutExpired("synthetic", 75)

            def kill(self):
                killed.append(True)

        with tempfile.TemporaryDirectory() as directory, patch.object(research, "tools_dir", return_value=Path(directory)), patch.object(research, "_stopping", False), patch.object(research.subprocess, "Popen", FakeProcess):
            result = research.collect_source("news", {"query": "synthetic"})
        self.assertEqual(result["status"], "failed")
        self.assertEqual(killed, [True])
        self.assertEqual(len(research._processes), 0)


if __name__ == "__main__":
    unittest.main()
