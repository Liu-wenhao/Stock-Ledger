import asyncio
from datetime import date, timedelta
import importlib.util
import io
import json
import os
import tempfile
import unittest
from unittest.mock import patch

import httpx
from pydantic import BaseModel

from scripts import run_tradingagents as bridge


@unittest.skipUnless(importlib.util.find_spec("tradingagents"), "Run with the isolated TradingAgents Python for SDK tests")
class TradingAgentsSDKTest(unittest.TestCase):
    def setUp(self):
        import requests
        from curl_cffi import requests as curl_requests

        self.workspace = tempfile.TemporaryDirectory(prefix="ledger-ta-sdk-test-")
        self.addCleanup(self.workspace.cleanup)
        for replacement in (
            patch.dict(os.environ, {"LEDGER_RESEARCH_AI_KEY": "synthetic-key-not-real", "LANGSMITH_TRACING": "false", "LANGCHAIN_TRACING_V2": "false"}),
            patch.object(bridge, "emit"),
            patch.object(requests.sessions.Session, "request"),
            patch.object(curl_requests.Session, "request"),
        ):
            replacement.start()
            self.addCleanup(replacement.stop)
        end = date(2026, 11, 20)
        rows = []
        for index in range(260):
            close = 100 + index * 0.1
            rows.append({"d": (end - timedelta(days=259 - index)).isoformat(), "o": close - 0.2, "h": close + 1, "l": close - 1, "c": close, "v": 1000})
        self.snapshot = {"ticker": "AAA", "symbol": "NASDAQ:AAA", "name": "Synthetic public company", "market": "us", "currency": "USD", "analysis_date": "2026-11-23", "bar_through": "2026-11-20", "bar_source": "synthetic saved data", "bars": rows, "collection_status": "completed", "input_truncated": False, "material_snapshot_at": "2026-11-23T06:00:00", "materials": [{"id": "synthetic-source", "category": "news", "source": "synthetic public source", "title": "Synthetic evidence", "summary": "No real financial data", "content": "", "published_at": "2026-11-20"}]}
        self.payload = {"snapshot": self.snapshot, "api": "responses", "base_url": "https://example.com/v1", "model": "gpt-6.1-sol", "max_output_tokens": 512, "max_model_calls": 24, "request_timeout": 10, "workspace": self.workspace.name}
        self.seen = []

    def response(self, request, output=None):
        body = json.loads(request.content)
        self.seen.append(body)
        identity = str(len(self.seen))
        output = output or [{"id": "msg_synthetic_" + identity, "type": "message", "status": "completed", "role": "assistant", "content": [{"type": "output_text", "text": "Rating: Hold\nSynthetic research only; no real investment conclusion.", "annotations": []}]}]
        return httpx.Response(200, json={"id": "resp_synthetic_" + identity, "object": "response", "created_at": 1795413600, "status": "completed", "model": "gpt-6.1-sol", "output": output, "usage": {"input_tokens": 20, "output_tokens": 10, "total_tokens": 30, "input_tokens_details": {"cached_tokens": 0}, "output_tokens_details": {"reasoning_tokens": 0}}})

    def close(self, client, async_client):
        client.close()
        asyncio.run(async_client.aclose())

    def test_official_graph_runs_all_roles_without_live_data_or_real_model_calls(self):
        from tradingagents.llm_clients.openai_client import NormalizedChatOpenAI

        budget = bridge.RequestBudget(self.payload)
        with patch.object(NormalizedChatOpenAI, "with_structured_output", side_effect=NotImplementedError("synthetic plain-text fixture")):
            graph, client, async_client = bridge.make_graph(self.payload, budget, transport=httpx.MockTransport(self.response))
            try:
                state, decision = graph.propagate("AAA", self.snapshot["analysis_date"])
                report = bridge.report_from_state(state, self.snapshot)
            finally:
                self.close(client, async_client)
        self.assertEqual(decision, "Hold")
        self.assertEqual(budget.calls, 12)
        self.assertEqual(len(self.seen), budget.calls)
        self.assertEqual(len(report["sections"]), 10)
        self.assertTrue(all(body["store"] is False and body["max_output_tokens"] == 512 and body["model"] == "gpt-6.1-sol" for body in self.seen))

    def test_responses_function_calling_parses_real_sdk_structured_output(self):
        class ConnectivityResult(BaseModel):
            ok: bool

        def respond(request):
            body = json.loads(request.content)
            name = body["tools"][0]["name"]
            return self.response(request, [{"type": "function_call", "id": "fc_synthetic", "call_id": "call_synthetic", "status": "completed", "name": name, "arguments": '{"ok":true}'}])

        budget = bridge.RequestBudget(self.payload)
        graph, client, async_client = bridge.make_graph(self.payload, budget, transport=httpx.MockTransport(respond))
        try:
            output = graph.deep_thinking_llm.with_structured_output(ConnectivityResult).invoke("Synthetic connectivity check; return ok=true")
            self.assertTrue(output.ok)
            self.assertEqual(budget.calls, 1)
            self.assertEqual(self.seen[0]["max_output_tokens"], 512)
        finally:
            self.close(client, async_client)

    def test_gateway_failure_is_not_retried_by_sdk(self):
        def failure(request):
            self.seen.append(json.loads(request.content))
            return httpx.Response(502, json={"error": {"message": "synthetic upstream failure", "type": "upstream_error"}})

        budget = bridge.RequestBudget(self.payload)
        graph, client, async_client = bridge.make_graph(self.payload, budget, transport=httpx.MockTransport(failure))
        try:
            with self.assertRaises(Exception):
                graph.quick_thinking_llm.invoke("Synthetic error test")
            self.assertEqual(budget.calls, 1)
            self.assertEqual(len(self.seen), 1)
        finally:
            self.close(client, async_client)

    def test_indicator_calculation_uses_saved_rows_and_refuses_external_fetches(self):
        import requests

        vendor = bridge.SavedDataVendor(self.snapshot)
        result = json.loads(vendor.verified_snapshot("AAA", "2026-11-23"))
        self.assertEqual(result["latest_completed_row"]["d"], "2026-11-20")
        self.assertAlmostEqual(result["indicators"]["close_200_sma"], 115.95)
        bridge.block_data_requests()
        with self.assertRaises(bridge.BudgetError):
            requests.get("https://example.com/must-not-be-fetched")

    def test_worker_main_emits_usage_without_key_or_real_requests(self):
        from tradingagents.llm_clients.openai_client import NormalizedChatOpenAI

        with patch.object(NormalizedChatOpenAI, "with_structured_output", side_effect=NotImplementedError("synthetic plain-text fixture")), patch.object(httpx, "HTTPTransport", return_value=httpx.MockTransport(self.response)), patch("sys.stdin", io.StringIO(json.dumps(self.payload))):
            bridge.main()
        result = bridge.emit.call_args_list[-1].args[0]
        self.assertEqual(result["type"], "result")
        self.assertEqual(result["model_calls"], 12)
        self.assertEqual(result["usage"]["total_tokens"], 360)
        self.assertNotIn("synthetic-key-not-real", json.dumps(result))


if __name__ == "__main__":
    unittest.main()
