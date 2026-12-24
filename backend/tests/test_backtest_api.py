from dataclasses import asdict
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backtest_fixtures import make_metrics
from app.api import portfolio
from app.core.database import Base, get_db
from app.main import MarketScopeMiddleware


class BacktestApiTest(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        api = FastAPI()
        api.add_middleware(MarketScopeMiddleware)
        api.include_router(portfolio.router)
        api.dependency_overrides[get_db] = lambda: self.db
        self.client = TestClient(api)

    def tearDown(self):
        self.client.close()
        self.db.close()
        self.engine.dispose()

    def test_normal_controls_and_quality_fields_are_not_filtered_out_of_response(self):
        payload = {
            "market": "cn", "currency": "CNY", "execution": "current_close",
            "risk_free_rate_pct": 4, "slippage_multiplier": 2, "warmup_bars": 120,
            "data_version": "synthetic-version", "complete": False, "closed_cycles": 1,
            "coverage": [{"symbol": "SSE:600000", "source": "market_bar", "complete": False}],
            "warnings": ["覆盖不足"], "cost": {"total_fees": 4},
            "items": [{"symbol": "SSE:600000", "trades": [{
                "symbol": "SSE:600000", "entry": "2026-11-17", "exit": "2026-11-19",
                "signal": "2026-11-17", "exit_signal": "2026-11-19",
            }]}],
        }
        with patch.object(portfolio, "run_book_backtest", return_value=payload) as replay:
            response = self.client.get("/api/analysis/backtest", params={
                "market": "cn", "start": "2026-11-01", "end": "2026-11-20",
                "execution": "current_close", "risk_free_rate_pct": 4, "slippage_multiplier": 2,
            })
        self.assertEqual(response.status_code, 200)
        options = replay.call_args.kwargs["options"]
        self.assertEqual(options.execution, "current_close")
        self.assertEqual(options.risk_free_rate_pct, 4)
        self.assertEqual(options.slippage_multiplier, 2)
        self.assertEqual(replay.call_args.args[1], "cn")
        report = response.json()
        self.assertEqual(report["currency"], "CNY")
        self.assertEqual(report["data_version"], "synthetic-version")
        self.assertEqual(report["coverage"][0]["source"], "market_bar")
        self.assertEqual(report["items"][0]["trades"][0]["exit_signal"], "2026-11-19")
        self.assertEqual(report["cost"]["total_fees"], 4)
        self.assertIsNone(report["return_pct"])

    def test_default_api_execution_is_current_close(self):
        with patch.object(portfolio, "run_book_backtest", return_value={"market": "us"}) as replay:
            response = self.client.get("/api/analysis/backtest")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(replay.call_args.kwargs["options"].execution, "current_close")

    def test_invalid_normal_controls_are_rejected_before_data_access(self):
        with patch.object(portfolio, "run_book_backtest") as replay:
            for params in (
                {"execution": "next_close"}, {"slippage_multiplier": 0}, {"slippage_multiplier": 6},
                {"slippage_multiplier": "nan"}, {"risk_free_rate_pct": -6}, {"risk_free_rate_pct": 31},
                {"risk_free_rate_pct": "inf"},
            ):
                with self.subTest(params=params):
                    self.assertEqual(self.client.get("/api/analysis/backtest", params=params).status_code, 422)
        replay.assert_not_called()

    def test_bad_date_range_is_rejected_on_both_endpoints(self):
        with patch.object(portfolio, "run_book_backtest") as normal, patch.object(portfolio, "run_rolling_validation") as rolling:
            for endpoint in ("/api/analysis/backtest", "/api/analysis/backtest/validation"):
                self.assertEqual(self.client.get(endpoint, params={"start": "2026-11-20", "end": "2026-11-01"}).status_code, 400)
        normal.assert_not_called()
        rolling.assert_not_called()

    def test_validation_settings_shared_range_and_nested_metrics_are_serialized(self):
        def validation(db, market, start, end, *, settings):
            return {
                "market": market, "currency": "CNY", "start": start, "end": end,
                "data_version": "frozen-synthetic", "settings": asdict(settings),
                "folds": [{
                    "index": 1, "train_start": "2023-01-03", "train_end": "2023-12-29",
                    "test_start": "2024-01-02", "test_end": "2024-03-29",
                    "training": make_metrics(), "test": make_metrics(), "stress": make_metrics(),
                }],
                "holdout": {"start": "2025-01-02", "end": "2025-03-31", "test": make_metrics(), "stress": make_metrics()},
                "summary": {"status": "insufficient", "total_folds": 1, "reasons": ["不足3折"]},
            }

        with patch.object(portfolio, "run_rolling_validation", side_effect=validation) as rolling:
            response = self.client.get("/api/analysis/backtest/validation", params={
                "market": "cn", "start": "2023-01-03", "end": "2025-03-31",
                "train_sessions": 120, "test_sessions": 40, "holdout_sessions": 30,
                "min_closed_cycles": 25, "risk_free_rate_pct": 2.5,
            })
        self.assertEqual(response.status_code, 200)
        report = response.json()
        self.assertEqual(report["settings"]["train_sessions"], 120)
        self.assertEqual(report["settings"]["risk_free_rate_pct"], 2.5)
        self.assertEqual(report["folds"][0]["stress"]["fees"], 3)
        self.assertEqual(report["holdout"]["test"]["closed_cycles"], 8)
        self.assertEqual(report["summary"]["status"], "insufficient")
        self.assertEqual(report["start"], "2023-01-03")
        self.assertEqual(rolling.call_args.args[1], "cn")

    def test_invalid_validation_settings_do_not_start_a_replay(self):
        with patch.object(portfolio, "run_rolling_validation") as rolling:
            for params in (
                {"train_sessions": 119}, {"train_sessions": "252.5"}, {"test_sessions": 19},
                {"holdout_sessions": 253}, {"min_closed_cycles": 4}, {"risk_free_rate_pct": "nan"},
            ):
                with self.subTest(params=params):
                    self.assertEqual(self.client.get("/api/analysis/backtest/validation", params=params).status_code, 422)
        rolling.assert_not_called()

    def test_calendar_or_budget_errors_are_clear_422_responses(self):
        for endpoint, function in (
            ("/api/analysis/backtest", "run_book_backtest"),
            ("/api/analysis/backtest/validation", "run_rolling_validation"),
        ):
            with self.subTest(endpoint=endpoint), patch.object(portfolio, function, side_effect=ValueError("不能使用未完成日线")):
                response = self.client.get(endpoint)
                self.assertEqual(response.status_code, 422)
                self.assertEqual(response.json()["detail"], "不能使用未完成日线")

    def test_backtest_symbols_endpoint_lists_held_before_closed(self):
        from datetime import datetime
        from decimal import Decimal
        from app.models.entities import Portfolio, SymbolMeta, Trade

        p = Portfolio(id=1, name="default")
        self.db.add(p)
        self.db.add_all([
            SymbolMeta(symbol="NVDA", yahoo_symbol="NVDA", name="NVIDIA"),
            SymbolMeta(symbol="AAPL", yahoo_symbol="AAPL", name="Apple"),
            SymbolMeta(symbol="SSE:600519", yahoo_symbol="600519.SS", name="贵州茅台"),
            Trade(portfolio_id=1, symbol="NVDA", side="Buy", qty=Decimal("10"), fill_price=Decimal("100"), closing_time=datetime(2026, 1, 2)),
            Trade(portfolio_id=1, symbol="AAPL", side="Buy", qty=Decimal("10"), fill_price=Decimal("200"), closing_time=datetime(2026, 1, 2)),
            Trade(portfolio_id=1, symbol="AAPL", side="Sell", qty=Decimal("10"), fill_price=Decimal("210"), closing_time=datetime(2026, 1, 5)),
            Trade(portfolio_id=1, symbol="SSE:600519", side="Buy", qty=Decimal("100"), fill_price=Decimal("1500"), closing_time=datetime(2026, 1, 2)),
        ])
        self.db.commit()

        res = self.client.get("/api/analysis/backtest/symbols", params={"market": "us"})
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(body["market"], "us")
        self.assertEqual(body["items"], [
            {"symbol": "NVDA", "name": "NVIDIA", "held": True},
            {"symbol": "AAPL", "name": "Apple", "held": False},
        ])

    def test_symbols_param_forwarded_and_blank_rejected(self):
        with patch.object(portfolio, "run_book_backtest", return_value={"market": "us"}) as replay:
            ok = self.client.get("/api/analysis/backtest", params={"symbols": " nvda, aapl, NVDA "})
            self.assertEqual(ok.status_code, 200)
            self.assertEqual(replay.call_args.kwargs["symbols"], ["NVDA", "AAPL"])
            bad = self.client.get("/api/analysis/backtest", params={"symbols": " , "})
            self.assertEqual(bad.status_code, 422)

        with patch.object(portfolio, "run_rolling_validation", return_value={
            "market": "us", "currency": "USD", "data_version": "v1",
            "settings": {"train_sessions": 252, "test_sessions": 63, "holdout_sessions": 63, "min_closed_cycles": 20, "risk_free_rate_pct": 0},
            "folds": [], "holdout": None, "summary": {"status": "insufficient", "total_folds": 0, "reasons": []},
        }) as rolling:
            ok = self.client.get("/api/analysis/backtest/validation", params={"symbols": "nvda"})
            self.assertEqual(ok.status_code, 200)
            self.assertEqual(rolling.call_args.kwargs["symbols"], ["NVDA"])
            bad = self.client.get("/api/analysis/backtest/validation", params={"symbols": ""})
            self.assertEqual(bad.status_code, 422)

    def test_resolve_symbols_rejects_out_of_scope_symbol(self):
        from datetime import datetime
        from decimal import Decimal
        from app.models.entities import Portfolio, Trade
        from app.services.ak_backtest import _resolve_symbols

        self.db.add(Portfolio(id=1, name="default"))
        self.db.add(Trade(portfolio_id=1, symbol="NVDA", side="Buy", qty=Decimal("10"), fill_price=Decimal("100"), closing_time=datetime(2026, 1, 2)))
        self.db.commit()

        self.assertEqual(_resolve_symbols(self.db, "us", ["nvda"]), ("NVDA",))
        with self.assertRaises(ValueError):
            _resolve_symbols(self.db, "us", ["TSLA"])


if __name__ == "__main__":
    unittest.main()
