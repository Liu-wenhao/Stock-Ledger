from datetime import date, datetime, timedelta
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx
from pydantic import SecretStr
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api import research as research_api
from app.core.auth import SESSION_COOKIE, csrf_token, token_hash
from app.core.auth_middleware import AuthenticationMiddleware
from app.core.config import Settings
from app.core.database import Base, get_db
from app.main import MarketScopeMiddleware
from app.models.entities import AuthSession, AuthUser, DailyBar, MarketBar, MarketSymbol, Portfolio, ResearchRun, SymbolMeta, Trade, TradingAgentsAnalysis
from app.schemas.research import ResearchRunDetail
from app.services import research, research_ai, trading_agents
from scripts.install_tradingagents import ROOT, install
from scripts.run_tradingagents import BudgetError, GuardedTransport, RequestBudget, SavedDataVendor, safe_error, strict_structured_invocation


class TradingAgentsTest(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.sessions = sessionmaker(bind=self.engine)
        self.db = self.sessions()
        self.db.add_all([Portfolio(id=1, name="Private synthetic book"), Portfolio(id=2, name="Other private book")])
        self.db.add_all([
            Trade(portfolio_id=1, symbol="NASDAQ:AAA", side="Buy", qty=10, fill_price=20, closing_time=datetime(2026, 10, 1)),
            Trade(portfolio_id=1, symbol="NASDAQ:BBB", side="Buy", qty=10, fill_price=20, closing_time=datetime(2026, 10, 1)),
            Trade(portfolio_id=1, symbol="NASDAQ:BBB", side="Sell", qty=10, fill_price=21, closing_time=datetime(2026, 10, 2)),
            Trade(portfolio_id=1, symbol="SSE:512890", side="Buy", qty=100, fill_price=1, closing_time=datetime(2026, 10, 1)),
            SymbolMeta(symbol="NASDAQ:AAA", yahoo_symbol="AAA", name="Public synthetic identity", currency="USD"),
            SymbolMeta(symbol="SSE:512890", yahoo_symbol="512890.SS", name="Synthetic ETF", currency="CNY"),
        ])
        for symbol in ("AAA", "BBB", "512890.SS"):
            self.db.add(DailyBar(symbol=symbol, bar_date=date(2026, 11, 20), open=20, high=22, low=19, close=21, volume=1000))
            self.db.add(DailyBar(symbol=symbol, bar_date=date(2026, 11, 23), open=999, high=1000, low=998, close=999, volume=1000))
        self.db.commit()
        self.config = Settings(_env_file=None, research_ai_api_key=SecretStr("synthetic-key-not-real"))
        for replacement in (
            patch.object(research_ai, "get_settings", return_value=self.config),
            patch.object(trading_agents, "get_settings", return_value=self.config),
            patch.object(trading_agents, "installed", return_value=True),
            patch.object(trading_agents, "_dispatch"),
            patch.object(trading_agents, "_stopping", False),
            patch.object(trading_agents, "frozen_through", return_value=date(2026, 11, 20)),
            patch.object(trading_agents, "cn_frozen", return_value=date(2026, 11, 20)),
            patch.object(trading_agents, "hk_frozen", return_value=date(2026, 11, 20)),
            patch.object(research_ai.requests, "Session", side_effect=AssertionError("no real model calls")),
        ):
            handle = replacement.start()
            if replacement.attribute == "_dispatch":
                self.dispatch = handle
            self.addCleanup(replacement.stop)

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def run_record(self, symbol="NASDAQ:AAA", market="us"):
        run = ResearchRun(
            id=f"synthetic-{self.db.query(ResearchRun).count()}", portfolio_id=1, market=market,
            symbol=symbol, name="Public synthetic identity", days=30, keywords="", sources_json='["news"]',
            request_key="synthetic", status="completed", created_at=trading_agents.utc_now(), finished_at=trading_agents.utc_now(),
            result_json=json.dumps({"materials": [{"id": "evidence-1", "category": "news", "source": "Synthetic public source", "title": "Public synthetic event", "summary": "Public material only", "content": "", "url": "https://example.com/evidence", "published_at": "2026-11-20", "fetched_at": "2026-11-23T06:00:00Z", "date_precision": "date", "fields": [], "engagement": {}}], "source_results": []}),
        )
        self.db.add(run)
        self.db.commit()
        return run

    def model_result(self, snapshot):
        return {"type": "result", "version": trading_agents.VERSION, "model_calls": 2, "usage": {"input_tokens": 100, "output_tokens": 50, "total_tokens": 150}, "report": {
            "analysis_date": snapshot["analysis_date"], "ticker": snapshot["ticker"], "rating": "Hold",
            "sections": [{"key": "final_decision", "title": "最终研究意见", "content": "合成研究结果，非交易指令。"}],
            "source_ids": [snapshot["materials"][0]["id"]], "limitations": ["Synthetic data only"],
        }}

    def client(self, authenticated=True):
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
            token = "c" * 43
            self.db.add(AuthUser(id=1, username="synthetic-user", password_hash="unused"))
            self.db.add(AuthSession(token_hash=token_hash(token), user_id=1, created_at=trading_agents.utc_now(), expires_at=trading_agents.utc_now() + timedelta(hours=1)))
            self.db.commit()
            client.cookies.set(SESSION_COOKIE, token)
            client.headers["X-CSRF-Token"] = csrf_token(token)
        return client

    def test_options_and_snapshot_are_local_and_do_not_include_private_book_or_key(self):
        run = self.run_record()
        with patch.object(trading_agents.subprocess, "Popen", side_effect=AssertionError("options cannot start a process")):
            options = trading_agents.options()
            snapshot = trading_agents.build_snapshot(self.db, run)
        self.assertTrue(options["available"])
        public = json.dumps([options, snapshot])
        for secret in ("synthetic-key-not-real", "Private synthetic book", "closing_time", "fill_price", "password_hash"):
            self.assertNotIn(secret, public)
        self.assertEqual(snapshot["bars"][-1]["d"], "2026-11-20")
        self.assertNotIn(999, [row["c"] for row in snapshot["bars"]])
        self.dispatch.assert_not_called()

    def test_full_market_history_is_preferred_and_missing_ohlc_is_not_invented(self):
        self.db.add(MarketSymbol(id=1, market="us", symbol="AAA"))
        self.db.add(MarketBar(symbol_id=1, bar_date=date(2026, 11, 20), close=42, volume=1000))
        self.db.commit()
        snapshot = trading_agents.build_snapshot(self.db, self.run_record())
        self.assertIn("market_bar", snapshot["bar_source"])
        self.assertEqual(snapshot["bars"][0]["c"], 42)
        self.assertIsNone(snapshot["bars"][0]["o"])

    def test_missing_history_or_materials_does_not_dispatch(self):
        run = self.run_record()
        self.db.query(DailyBar).delete()
        self.db.commit()
        with self.assertRaises(ValueError):
            trading_agents.request_analysis(self.db, run)
        run.result_json = '{"materials":[]}'
        self.db.commit()
        with self.assertRaises(ValueError):
            trading_agents.request_analysis(self.db, run)
        self.dispatch.assert_not_called()

    def test_missing_key_or_installation_does_not_dispatch(self):
        run = self.run_record()
        self.config.research_ai_api_key = SecretStr("")
        self.assertFalse(trading_agents.options()["available"])
        with self.assertRaises(research_ai.AIUnavailable):
            trading_agents.request_analysis(self.db, run)
        self.config.research_ai_api_key = SecretStr("synthetic-key-not-real")
        with patch.object(trading_agents, "installed", return_value=False), self.assertRaises(research_ai.AIUnavailable):
            trading_agents.request_analysis(self.db, run)
        self.dispatch.assert_not_called()

    def test_api_requires_auth_csrf_explicit_consent_and_local_configuration(self):
        run = self.run_record()
        path = f"/api/research/runs/{run.id}/tradingagents"
        with self.client(False) as client:
            self.assertEqual(client.post(path, json={"confirmed": True}).status_code, 401)
        with self.client() as client:
            for payload in ({}, {"confirmed": False}, {"confirmed": 1}, {"confirmed": "true"}, {"confirmed": True, "api_key": "secret"}):
                self.assertEqual(client.post(path, json=payload).status_code, 422)
            self.assertEqual(client.post(path + "?portfolio_id=2", json={"confirmed": True}).status_code, 404)
            self.assertEqual(client.post(path + "?market=cn", json={"confirmed": True}).status_code, 404)
            client.headers.pop("X-CSRF-Token")
            self.assertEqual(client.post(path, json={"confirmed": True}).status_code, 403)
        self.dispatch.assert_not_called()

    def test_fast_submission_active_and_saved_deduplication_and_read_only_refresh(self):
        run = self.run_record()
        with self.client() as client:
            path = f"/api/research/runs/{run.id}/tradingagents"
            first = client.post(path, json={"confirmed": True})
            self.assertEqual(first.status_code, 202)
            self.assertEqual(first.json()["tradingagents"]["status"], "queued")
            self.assertTrue(client.post(path, json={"confirmed": True}).json()["reused"])
            self.dispatch.assert_called_once_with(run.id)
            snapshot = json.loads(self.db.get(TradingAgentsAnalysis, run.id).input_json)

            def simulated(run_id, saved, config, progress):
                progress(2)
                return self.model_result(saved)

            with patch.object(trading_agents, "_run_isolated", side_effect=simulated) as model:
                trading_agents.analyze_run(run.id, self.sessions)
                trading_agents.analyze_run(run.id, self.sessions)
                model.assert_called_once()
            for path in (f"/api/research/runs/{run.id}", "/api/research/runs", "/api/research/options"):
                response = client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertNotIn("synthetic-key-not-real", response.text)
            final = client.post(f"/api/research/runs/{run.id}/tradingagents", json={"confirmed": True})
            self.assertTrue(final.json()["reused"])
            self.assertEqual(final.json()["tradingagents"]["model_calls"], 2)
            self.assertEqual(final.json()["tradingagents"]["usage"]["total_tokens"], 150)
            ResearchRunDetail.model_validate(final.json())
            self.assertEqual(final.json()["tradingagents"]["result"]["ticker"], snapshot["ticker"])
        self.dispatch.assert_called_once()

    def test_closed_and_cn_etf_symbols_are_allowed_but_watch_only_is_not(self):
        for symbol, market in (("NASDAQ:BBB", "us"), ("SSE:512890", "cn")):
            run = self.run_record(symbol, market)
            self.assertFalse(trading_agents.request_analysis(self.db, run))
            row = self.db.get(TradingAgentsAnalysis, run.id)
            row.status = "failed"
            self.db.commit()
        run = self.run_record("NASDAQ:NOTHELD")
        with self.assertRaises(ValueError):
            trading_agents.request_analysis(self.db, run)

    def test_only_one_task_can_run_and_collection_does_not_auto_start_tradingagents(self):
        first = self.run_record()
        trading_agents.request_analysis(self.db, first)
        with self.assertRaises(trading_agents.TradingAgentsBusy):
            trading_agents.request_analysis(self.db, self.run_record("NASDAQ:BBB"))
        run = self.run_record()
        run.status = "running"
        self.db.commit()
        with self.assertRaises(trading_agents.TradingAgentsBusy):
            trading_agents.request_analysis(self.db, run)
        self.dispatch.assert_called_once()

    def test_new_attempt_failure_preserves_saved_report_without_automatic_retry(self):
        run = self.run_record()
        trading_agents.request_analysis(self.db, run)
        with patch.object(trading_agents, "_run_isolated", side_effect=lambda identity, snapshot, config, progress: self.model_result(snapshot)):
            trading_agents.analyze_run(run.id, self.sessions)
        self.db.expire_all()
        saved = self.db.get(TradingAgentsAnalysis, run.id).result_json
        self.config.tradingagents_max_output_tokens = 1024
        trading_agents.request_analysis(self.db, run)
        with patch.object(trading_agents, "_run_isolated", side_effect=trading_agents.TradingAgentsError("Synthetic upstream unavailable")) as model:
            trading_agents.analyze_run(run.id, self.sessions)
            trading_agents.analyze_run(run.id, self.sessions)
            model.assert_called_once()
        self.db.expire_all()
        row = self.db.get(TradingAgentsAnalysis, run.id)
        self.assertEqual(row.status, "failed")
        self.assertEqual(row.result_json, saved)
        self.assertIsNotNone(row.result_at)

    def test_queued_configuration_change_and_restart_do_not_call_model(self):
        run = self.run_record()
        trading_agents.request_analysis(self.db, run)
        self.config.research_ai_api = "chat_completions"
        with patch.object(trading_agents, "_run_isolated") as model:
            trading_agents.analyze_run(run.id, self.sessions)
            model.assert_not_called()
        self.db.expire_all()
        self.assertEqual(self.db.get(TradingAgentsAnalysis, run.id).status, "failed")
        trading_agents.request_analysis(self.db, run)
        trading_agents.recover_analyses(self.db)
        self.assertEqual(self.db.get(TradingAgentsAnalysis, run.id).status, "interrupted")
        with patch.object(trading_agents, "_run_isolated") as model:
            trading_agents.analyze_run(run.id, self.sessions)
            model.assert_not_called()

    def test_unknown_source_or_wrong_ticker_is_rejected(self):
        snapshot = trading_agents.build_snapshot(self.db, self.run_record())
        result = self.model_result(snapshot)
        result["report"]["source_ids"] = ["not-collected"]
        with self.assertRaises(ValueError):
            trading_agents.validate_result(result, snapshot)
        result = self.model_result(snapshot)
        result["report"]["ticker"] = "OTHER"
        with self.assertRaises(ValueError):
            trading_agents.validate_result(result, snapshot)


class TradingAgentsBridgeTest(unittest.TestCase):
    def payload(self):
        return {"api": "responses", "base_url": "https://example.com/v1", "model": "gpt-6.1-sol", "max_output_tokens": 512, "max_model_calls": 2}

    def body(self):
        return {"model": "gpt-6.1-sol", "max_output_tokens": 512, "store": False, "input": "synthetic test"}

    def test_transport_limits_calls_and_never_switches_protocol_or_destination(self):
        budget = RequestBudget(self.payload())
        network = Mock(return_value=httpx.Response(200, json={"ok": True}))
        with patch("scripts.run_tradingagents.emit") as progress, httpx.Client(transport=GuardedTransport(budget, httpx.MockTransport(network))) as client:
            for _ in range(2):
                self.assertEqual(client.post(budget.address, json=self.body()).status_code, 200)
            with self.assertRaises(BudgetError):
                client.post(budget.address, json=self.body())
            with self.assertRaises(BudgetError):
                client.post("https://example.com/v1/chat/completions", json=self.body())
            with self.assertRaises(BudgetError):
                client.post("https://other.example.com/v1/responses", json=self.body())
        self.assertEqual(network.call_count, 2)
        self.assertEqual(progress.call_count, 2)
        self.assertEqual(budget.calls, 2)

    def test_missing_token_limit_or_storage_policy_is_blocked_before_network(self):
        for update in ({"max_output_tokens": 1000}, {"max_output_tokens": None}, {"store": True}, {"model": "other-model"}):
            budget = RequestBudget(self.payload())
            with self.assertRaises(BudgetError):
                budget.acquire(budget.address, {**self.body(), **update})
            self.assertEqual(budget.calls, 0)

    def test_structured_failure_is_not_retried_as_free_text(self):
        model = Mock()
        model.invoke.side_effect = RuntimeError("synthetic 502")
        with self.assertRaises(RuntimeError):
            strict_structured_invocation(model, "synthetic", "manager")
        model.invoke.assert_called_once()
        self.assertIsNone(strict_structured_invocation(None, "synthetic", "manager"))

    def test_data_vendor_never_fabricates_future_or_missing_prices_and_indicators(self):
        vendor = SavedDataVendor({"ticker": "AAA", "symbol": "NASDAQ:AAA", "analysis_date": "2026-11-23", "bar_through": "2026-11-20", "bar_source": "synthetic stored data", "bars": [{"d": "2026-11-20", "o": None, "h": None, "l": None, "c": 42, "v": 100}], "materials": []})
        text = vendor.stock_data("AAA", "2026-11-01", "2099-01-01")
        self.assertIn("2026-11-20,,,,42,100", text)
        self.assertNotIn("2099", text)
        self.assertIn("DATA_UNAVAILABLE", vendor.stock_data("OTHER", "2026-11-01", "2026-11-20"))
        self.assertIn("DATA_UNAVAILABLE", vendor.indicators("AAA", "close_200_sma", "2026-11-23"))
        self.assertIn("DATA_UNAVAILABLE", vendor.route("get_balance_sheet", "AAA"))

    def test_error_message_never_echoes_upstream_body_or_secret(self):
        error = RuntimeError("private upstream body and account details")
        error.status_code, error.request_id = 502, "req_synthetic"
        self.assertIn("HTTP 502", safe_error(error))
        self.assertIn("req_synthetic", safe_error(error))
        self.assertNotIn("private upstream", safe_error(error))
        with patch.dict("os.environ", {"LEDGER_RESEARCH_AI_KEY": "synthetic-key-not-real"}):
            error.request_id = "synthetic-key-not-real"
            self.assertNotIn("synthetic-key-not-real", safe_error(error))

    def test_installer_never_modifies_backend_environment(self):
        with patch("scripts.install_tradingagents.subprocess.run") as process:
            for directory in (ROOT, ROOT / ".tools" / "tradingagents"):
                with self.assertRaises(ValueError):
                    install(Path(directory))
            process.assert_not_called()


if __name__ == "__main__":
    unittest.main()
