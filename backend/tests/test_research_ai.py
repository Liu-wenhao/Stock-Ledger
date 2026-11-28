from datetime import datetime, timedelta
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
import requests
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api import research as research_api
from app.core.auth import SESSION_COOKIE, csrf_token, token_hash
from app.core.auth_middleware import AuthenticationMiddleware
from app.core.config import Settings
from app.core.database import Base, get_db
from app.main import MarketScopeMiddleware
from app.models.entities import AuthSession, AuthUser, Portfolio, ResearchAnalysis, ResearchRun, SymbolMeta, Trade
from app.schemas.research import ResearchRequest, ResearchRunDetail
from app.services import research, research_ai
from scripts.setup_research_ai import write_configuration


class ResearchAITest(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.sessions = sessionmaker(bind=self.engine)
        self.db = self.sessions()
        self.db.add_all([Portfolio(id=1, name="Private synthetic book"), Portfolio(id=2, name="Other synthetic book")])
        self.db.add_all([
            Trade(portfolio_id=1, symbol="NASDAQ:RKLB", side="Buy", qty=10, fill_price=20, closing_time=datetime(2026, 10, 1, 22)),
            Trade(portfolio_id=1, symbol="AMEX:GLD", side="Buy", qty=5, fill_price=100, closing_time=datetime(2026, 10, 1, 22)),
            Trade(portfolio_id=1, symbol="SSE:512890", side="Buy", qty=100, fill_price=1, closing_time=datetime(2026, 10, 1, 10)),
            SymbolMeta(symbol="NASDAQ:RKLB", yahoo_symbol="RKLB", name="Rocket Lab"),
        ])
        self.db.commit()
        self.config = Settings(_env_file=None, research_ai_api_key=SecretStr("synthetic-key-not-real"))
        replacements = {
            "settings_mock": patch.object(research_ai, "get_settings", return_value=self.config),
            "collect_dispatch": patch.object(research, "_dispatch"),
            "ai_dispatch": patch.object(research_ai, "_dispatch"),
            "collect_stopping": patch.object(research, "_stopping", False),
            "ai_stopping": patch.object(research_ai, "_stopping", False),
            "sources": patch.object(research, "source_options", return_value=[{"key": key, **value, "available": True} for key, value in research.SOURCES.items()]),
            "network": patch.object(research_ai.requests, "Session", side_effect=AssertionError("no real model calls in tests")),
        }
        for name, replacement in replacements.items():
            setattr(self, name, replacement.start())
            self.addCleanup(replacement.stop)

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def queued(self, **kwargs):
        request = ResearchRequest(symbol=kwargs.pop("symbol", "NASDAQ:RKLB"), sources=["news"], **kwargs)
        payload = research.start_run(self.db, request, 1, "cn" if request.symbol.startswith("SSE:") else "us")
        return self.db.get(ResearchRun, payload["id"])

    def completed(self, **kwargs):
        run = self.queued(**kwargs)
        through = run.created_at.date()
        material = research.normalize_materials([{"title": "Synthetic public launch report", "url": "https://example.com/launch", "published_at": through.isoformat(), "summary": "Synthetic publicly reported event, not investment advice."}], "news", through - timedelta(days=30), through)[0]
        run.status = "completed"
        run.result_json = json.dumps({"source_results": [{"key": "news", **research.SOURCES["news"], "status": "completed", "count": 1}], "materials": [material]})
        run.finished_at = research.utc_now()
        self.db.commit()
        return run

    def report_data(self, snapshot):
        identity = snapshot["materials"][0]["id"]
        return {"summary": "合成材料显示有一项公开事件，影响仍需核实。", "sentiment": "neutral", "confidence": "low", "summary_source_ids": [identity], "findings": [{"category": "event", "basis": "reported", "title": "示例事件", "detail": "只引用已采集的示例材料，不编造财务数据。", "source_ids": [identity]}], "limitations": ["示例材料不代表真实新闻。"]}

    def model_result(self, run):
        snapshot = research_ai.build_snapshot(run)
        return research_ai.validate_report(json.dumps(self.report_data(snapshot)), snapshot), {"input_tokens": 100, "output_tokens": 200, "total_tokens": 300}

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
            token = "b" * 43
            self.db.add(AuthUser(id=1, username="synthetic-user", password_hash="unused"))
            self.db.add(AuthSession(token_hash=token_hash(token), user_id=1, created_at=research.utc_now(), expires_at=research.utc_now() + timedelta(hours=1)))
            self.db.commit()
            client.cookies.set(SESSION_COOKIE, token)
            client.headers["X-CSRF-Token"] = csrf_token(token)
        return client

    def test_options_are_local_and_never_expose_key(self):
        result = research.options(self.db, 1, "us")
        self.assertTrue(result["ai"]["configured"])
        self.assertEqual(result["ai"]["model"], "gpt-6.1-sol")
        self.assertEqual(result["ai"]["provider"], "zorv.cc")
        self.assertNotIn("synthetic-key-not-real", json.dumps(result))
        self.network.assert_not_called()

    def test_missing_key_keeps_collection_available_and_rejects_paid_pipeline(self):
        self.config.research_ai_api_key = SecretStr("")
        self.assertFalse(research_ai.options()["configured"])
        run = self.completed()
        with self.assertRaises(research_ai.AIUnavailable):
            research_ai.request_analysis(self.db, run)
        count = self.db.query(ResearchRun).count()
        with self.assertRaises(research_ai.AIUnavailable):
            self.queued(analyze=True)
        self.assertEqual(self.db.query(ResearchRun).count(), count)
        self.assertEqual(self.db.query(ResearchAnalysis).count(), 0)
        self.ai_dispatch.assert_not_called()

    def test_invalid_or_plaintext_remote_configuration_is_not_available(self):
        for address in ("http://example.com/v1", "https://user:secret@example.com/v1", "https://example.com/v1?key=secret", "https://example.com:bad/v1"):
            with self.subTest(address=address):
                self.config.research_ai_base_url = address
                self.assertFalse(research_ai.options()["configured"])
        self.config.research_ai_base_url = "http://127.0.0.1:11434/v1"
        self.assertTrue(research_ai.options()["configured"])

    def test_analysis_posts_are_fast_and_deduplicate_active_and_saved_results(self):
        run = self.completed()
        with self.client() as client, patch.object(research_ai, "call_model", return_value=self.model_result(run)) as model:
            response = client.post(f"/api/research/runs/{run.id}/analysis")
            self.assertEqual(response.status_code, 202)
            self.assertEqual(response.json()["analysis"]["status"], "queued")
            model.assert_not_called()
            second = client.post(f"/api/research/runs/{run.id}/analysis")
            self.assertTrue(second.json()["reused"])
            self.ai_dispatch.assert_called_once_with(run.id)
            research_ai.analyze_run(run.id, self.sessions)
            research_ai.analyze_run(run.id, self.sessions)
            model.assert_called_once()
            for method, path in (("GET", f"/api/research/runs/{run.id}"), ("GET", "/api/research/runs"), ("POST", f"/api/research/runs/{run.id}/analysis")):
                response = client.request(method, path)
                self.assertIn(response.status_code, (200, 202))
                self.assertNotIn("synthetic-key-not-real", response.text)
            self.assertEqual(response.json()["analysis"]["status"], "completed")
            self.assertTrue(response.json()["reused"])
            self.assertEqual(response.json()["analysis"]["usage"]["total_tokens"], 300)
            model.assert_called_once()
            self.ai_dispatch.assert_called_once()

    def test_no_materials_or_manual_analysis_during_collection_does_not_call_model(self):
        run = self.queued()
        with self.assertRaises(research_ai.AIBusy):
            research_ai.request_analysis(self.db, run)
        run.status = "failed"
        self.db.commit()
        with self.assertRaises(ValueError):
            research_ai.request_analysis(self.db, run)
        self.ai_dispatch.assert_not_called()

    def test_opt_in_pipeline_waits_then_analyzes_partial_saved_materials(self):
        run = self.queued(analyze=True)
        self.assertEqual(self.db.get(ResearchAnalysis, run.id).status, "waiting")
        self.ai_dispatch.assert_not_called()
        collected = {"status": "partial", "note": "Synthetic partial source", "items": [{"title": "Synthetic evidence", "url": "https://example.com/evidence"}]}
        with patch.object(research, "collect_source", return_value=collected):
            research.collect_run(run.id, self.sessions)
        self.db.expire_all()
        self.assertEqual(self.db.get(ResearchRun, run.id).status, "partial")
        self.assertEqual(self.db.get(ResearchAnalysis, run.id).status, "queued")
        self.ai_dispatch.assert_called_once_with(run.id)
        run = self.db.get(ResearchRun, run.id)
        with patch.object(research_ai, "call_model", return_value=self.model_result(run)) as model:
            research_ai.analyze_run(run.id, self.sessions)
        self.db.expire_all()
        detail = research.run_payload(run, detail=True)
        self.assertEqual(detail["analysis"]["status"], "completed")
        model.assert_called_once()
        ResearchRunDetail.model_validate(detail)

    def test_empty_collection_skips_model_and_plain_collection_stays_free(self):
        for opt_in in (False, True):
            run = self.queued(analyze=opt_in)
            with patch.object(research, "collect_source", return_value={"status": "completed", "items": []}):
                research.collect_run(run.id, self.sessions)
            self.db.expire_all()
            analysis = self.db.get(ResearchAnalysis, run.id)
            if opt_in:
                self.assertEqual(analysis.status, "skipped")
            else:
                self.assertIsNone(analysis)
        self.ai_dispatch.assert_not_called()

    def test_repeated_collection_can_attach_ai_without_duplicate_collection(self):
        first = self.queued()
        second = self.queued(analyze=True)
        self.assertEqual(first.id, second.id)
        self.collect_dispatch.assert_called_once()
        self.assertEqual(self.db.query(ResearchAnalysis).count(), 1)
        self.assertEqual(self.db.get(ResearchAnalysis, first.id).status, "waiting")

    def test_maximum_two_analysis_jobs_and_recovery_do_not_automatically_retry(self):
        self.queued(analyze=True)
        self.queued(symbol="AMEX:GLD", analyze=True)
        with self.assertRaises((research_ai.AIBusy, research.ResearchBusy)):
            self.queued(symbol="SSE:512890", analyze=True)
        research.recover_runs(self.db)
        research_ai.recover_analyses(self.db)
        self.assertTrue(all(row.status == "interrupted" for row in self.db.query(ResearchAnalysis).all()))
        self.ai_dispatch.assert_not_called()

    def test_failed_new_attempt_keeps_old_report_and_never_retries_automatically(self):
        run = self.completed()
        research_ai.request_analysis(self.db, run)
        with patch.object(research_ai, "call_model", return_value=self.model_result(run)):
            research_ai.analyze_run(run.id, self.sessions)
        self.db.expire_all()
        saved = self.db.get(ResearchAnalysis, run.id).result_json
        self.config.research_ai_api = "chat_completions"
        research_ai.request_analysis(self.db, run)
        with patch.object(research_ai, "call_model", side_effect=research_ai.AIError("Synthetic timeout")) as model:
            research_ai.analyze_run(run.id, self.sessions)
            research_ai.analyze_run(run.id, self.sessions)
            model.assert_called_once()
        self.db.expire_all()
        row = self.db.get(ResearchAnalysis, run.id)
        self.assertEqual(row.status, "failed")
        self.assertEqual(row.result_json, saved)
        self.assertIsNotNone(row.result_at)

    def test_configuration_change_while_queued_stops_before_paid_call(self):
        run = self.completed()
        research_ai.request_analysis(self.db, run)
        self.config.research_ai_base_url = "https://example.com/v1"
        with patch.object(research_ai, "call_model") as model:
            research_ai.analyze_run(run.id, self.sessions)
        self.db.expire_all()
        self.assertEqual(self.db.get(ResearchAnalysis, run.id).status, "failed")
        model.assert_not_called()

    def test_analysis_api_auth_csrf_scope_and_configuration_body(self):
        run = self.completed()
        path = f"/api/research/runs/{run.id}/analysis"
        with self.client(authenticated=False) as client:
            self.assertEqual(client.post(path).status_code, 401)
        with self.client() as client:
            self.assertEqual(client.post(path + "?market=cn").status_code, 404)
            self.assertEqual(client.post(path + "?portfolio_id=2").status_code, 404)
            self.assertEqual(client.post(path, json={"api_key": "synthetic"}).status_code, 422)
            client.headers.pop("X-CSRF-Token")
            self.assertEqual(client.post(path).status_code, 403)
        self.ai_dispatch.assert_not_called()

    def test_input_is_bounded_public_data_with_balanced_source_coverage(self):
        run = self.completed()
        items = []
        for category in ("news", "social", "company"):
            items.extend({"id": f"{category}-{index}", "category": category, "title": "Synthetic", "source": "Example", "summary": "摘要" * 2000, "content": "正文" * 8000, "fields": [{"label": "Public", "value": "公开" * 300}], "published_at": None} for index in range(40))
        run.result_json = json.dumps({"materials": items})
        self.db.commit()
        snapshot = research_ai.build_snapshot(run)
        self.assertLessEqual(len(json.dumps(snapshot, ensure_ascii=False)), research_ai.MAX_INPUT_CHARACTERS)
        self.assertLessEqual(len(snapshot["materials"]), research_ai.MAX_MATERIALS)
        self.assertEqual({item["category"] for item in snapshot["materials"]}, {"news", "social", "company"})
        self.assertTrue(snapshot["input_truncated"])
        self.assertEqual(snapshot["total_material_count"], 120)
        serialized = json.dumps(snapshot)
        for private in ("Private synthetic book", "synthetic-key-not-real", "fill_price", '"qty"', "portfolio_id", "password"):
            self.assertNotIn(private, serialized)

    def test_unknown_citations_and_unsupported_claims_are_rejected(self):
        snapshot = research_ai.build_snapshot(self.completed())
        for mutation in ("unknown", "no-summary-evidence", "no-finding-evidence", "extra-url"):
            data = self.report_data(snapshot)
            if mutation == "unknown":
                data["findings"][0]["source_ids"] = ["invented-id"]
            elif mutation == "no-summary-evidence":
                data["summary_source_ids"] = []
            elif mutation == "no-finding-evidence":
                data["findings"][0]["source_ids"] = []
            else:
                data["url"] = "https://example.com/invented"
            with self.subTest(mutation=mutation), self.assertRaises(ValueError):
                research_ai.validate_report(json.dumps(data), snapshot)

    def test_only_social_materials_force_low_evidence_confidence(self):
        snapshot = research_ai.build_snapshot(self.completed())
        snapshot["materials"][0].update(category="social", published_at=None)
        snapshot["input_truncated"] = True
        data = self.report_data(snapshot)
        data["confidence"] = "high"
        report = research_ai.validate_report(json.dumps(data), snapshot)
        self.assertEqual(report.confidence, "low")
        self.assertTrue(any("发布日期" in note for note in report.limitations))
        self.assertTrue(any("摘录" in note for note in report.limitations))

    def response_client(self, payload, *, status=200, chunks=None):
        factory = MagicMock()
        client = factory.return_value.__enter__.return_value
        response = client.post.return_value.__enter__.return_value
        response.status_code = status
        response.headers = {}
        response.iter_content.return_value = chunks if chunks is not None else [json.dumps(payload).encode()]
        return factory, client

    def test_responses_and_chat_payloads_use_only_selected_protocol_and_model(self):
        snapshot = research_ai.build_snapshot(self.completed())
        output = json.dumps(self.report_data(snapshot))
        for api in ("responses", "chat_completions"):
            self.config.research_ai_api = api
            payload = {"status": "completed", "output": [{"type": "message", "content": [{"type": "output_text", "text": output}]}], "usage": {"input_tokens": 100, "output_tokens": 200}} if api == "responses" else {"choices": [{"finish_reason": "stop", "message": {"content": output}}], "usage": {"prompt_tokens": 100, "completion_tokens": 200}}
            factory, client = self.response_client(payload)
            with self.subTest(api=api), patch.object(research_ai.requests, "Session", factory):
                report, usage = research_ai.call_model(snapshot, self.config)
            self.assertEqual(report.sentiment, "neutral")
            self.assertEqual(usage["total_tokens"], 300)
            client.post.assert_called_once()
            expected = "responses" if api == "responses" else "chat/completions"
            self.assertEqual(client.post.call_args.args[0], "https://zorv.cc/v1/" + expected)
            body = client.post.call_args.kwargs["json"]
            self.assertEqual(body["model"], "gpt-6.1-sol")
            self.assertFalse(body["store"])
            self.assertFalse(client.post.call_args.kwargs["allow_redirects"])
            self.assertNotIn("synthetic-key-not-real", json.dumps(body))
            request = requests.Request("POST", "https://example.com").prepare()
            self.assertEqual(client.auth(request).headers["Authorization"], "Bearer synthetic-key-not-real")

    def test_http_errors_timeout_and_invalid_output_are_safe_and_not_retried(self):
        snapshot = research_ai.build_snapshot(self.completed())
        failures = [
            (401, {"error": {"message": "synthetic-key-not-real"}}),
            (429, {"error": "private account balance"}),
            (502, {"error": {"message": "private upstream details"}}),
            (302, {}),
            (200, {"status": "incomplete", "output": []}),
            (200, {"status": "completed", "output": [{"type": "message", "content": [{"type": "refusal", "refusal": "not allowed"}]}]}),
            (200, {"status": "completed", "output": [{"type": "message", "content": [{"type": "output_text", "text": "not json"}]}]}),
        ]
        for status, payload in failures:
            factory, client = self.response_client(payload, status=status)
            with self.subTest(status=status, payload=payload), patch.object(research_ai.requests, "Session", factory), self.assertRaises(research_ai.AIError) as raised:
                research_ai.call_model(snapshot, self.config)
            self.assertNotIn("synthetic-key-not-real", str(raised.exception))
            self.assertNotIn("private account balance", str(raised.exception))
            self.assertNotIn("private upstream details", str(raised.exception))
            client.post.assert_called_once()
        factory, client = self.response_client({})
        client.post.side_effect = requests.Timeout("synthetic-key-not-real")
        with patch.object(research_ai.requests, "Session", factory), self.assertRaises(research_ai.AIError) as raised:
            research_ai.call_model(snapshot, self.config)
        self.assertNotIn("synthetic-key-not-real", str(raised.exception))
        client.post.assert_called_once()

    def test_gateway_errors_are_distinct_from_auth_and_parameter_errors(self):
        snapshot = research_ai.build_snapshot(self.completed())
        cases = ((502, "模型网关"), (503, "暂不可用"), (504, "等待上游超时"), (401, "密钥认证"), (400, "参数不兼容"), (404, "接口或模型不存在"))
        for status, explanation in cases:
            factory, client = self.response_client({"error": {"code": "upstream_error", "message": "do not expose private account information"}}, status=status)
            client.post.return_value.__enter__.return_value.headers = {"x-request-id": "req_synthetic123"}
            with self.subTest(status=status), patch.object(research_ai.requests, "Session", factory), self.assertRaises(research_ai.AIError) as raised:
                research_ai.call_model(snapshot, self.config)
            self.assertIn(explanation, str(raised.exception))
            self.assertIn("upstream_error", str(raised.exception))
            self.assertIn("req_synthetic123", str(raised.exception))
            self.assertNotIn("private account", str(raised.exception))
            client.post.assert_called_once()

    def test_http_diagnostics_hide_keys_html_and_invalid_identifiers(self):
        response = MagicMock()
        response.status_code = 502
        response.headers = {"x-request-id": "synthetic-key-not-real"}
        response.iter_content.return_value = [json.dumps({"error": {"code": "synthetic-key-not-real", "type": "<script>secret</script>", "message": "Authorization: Bearer synthetic-key-not-real", "request_id": "sk-sensitive"}}).encode()]
        with self.assertLogs(research_ai.logger, level="WARNING") as captured:
            failure = research_ai._http_failure(response, self.config, time.monotonic())
        output = str(failure) + str(captured.output)
        for secret in ("synthetic-key-not-real", "<script>", "sk-sensitive", "Authorization"):
            self.assertNotIn(secret, output)
        self.assertIn("HTTP 502", str(failure))
        response.iter_content.return_value = [b"<html>private upstream page</html>"]
        self.assertNotIn("private upstream page", str(research_ai._http_failure(response, self.config, time.monotonic())))

    def test_error_body_is_bounded_and_preserves_status_if_reading_fails(self):
        response = MagicMock()
        response.status_code = 502
        response.headers = {}
        response.iter_content.return_value = [b"a" * 17000]
        self.assertIn("HTTP 502", str(research_ai._http_failure(response, self.config, time.monotonic())))
        response.iter_content.side_effect = requests.Timeout("private response details")
        failure = research_ai._http_failure(response, self.config, time.monotonic())
        self.assertIn("HTTP 502", str(failure))
        self.assertNotIn("private response details", str(failure))

    def test_oversized_model_reply_is_stopped_without_saving_it(self):
        snapshot = research_ai.build_snapshot(self.completed())
        factory, client = self.response_client({}, chunks=[b"a" * 800001])
        with patch.object(research_ai.requests, "Session", factory), self.assertRaises(research_ai.AIError):
            research_ai.call_model(snapshot, self.config)
        client.post.assert_called_once()

    def test_local_setup_preserves_unrelated_config_and_replaces_duplicate_keys(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ".env"
            path.write_text('# keep this comment\nNEWS_INGEST_TOKEN=do-not-change\nRESEARCH_AI_API_KEY=old-synthetic\nRESEARCH_AI_API_KEY=duplicate\n', encoding="utf-8")
            write_configuration(path, {"RESEARCH_AI_API_KEY": "synthetic-key-not-real", "RESEARCH_AI_MODEL": "gpt-6.1-sol"})
            text = path.read_text(encoding="utf-8")
            self.assertIn("# keep this comment", text)
            self.assertIn("NEWS_INGEST_TOKEN=do-not-change", text)
            self.assertEqual(text.count("RESEARCH_AI_API_KEY="), 1)
            config = Settings(_env_file=path)
            self.assertEqual(config.research_ai_api_key.get_secret_value(), "synthetic-key-not-real")
            self.assertEqual(config.research_ai_model, "gpt-6.1-sol")
