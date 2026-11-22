from dataclasses import replace
from datetime import date, datetime
import unittest
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backtest_fixtures import make_bars, make_metrics, make_snapshot
from app.core.database import Base
from app.models.entities import Trade
from app.schemas.portfolio import BacktestValidationResponse
from app.services import ak_backtest, backtest_validation
from app.services.backtest_quality import coverage_row
from app.services.backtest_validation import ValidationSettings, assessment, evaluation_metrics, split_windows


class BacktestValidationTest(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        ak_backtest._cache.clear()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()
        ak_backtest._cache.clear()

    def _assessment_input(self, cycles=8):
        folds = [{"test": make_metrics(cycles), "stress": make_metrics(cycles)} for index in range(3)]
        holdout = {"test": make_metrics(6), "stress": make_metrics(6)}
        return folds, holdout, [{"complete": True}]

    def test_settings_require_bounded_whole_session_counts(self):
        for options in (
            {"train_sessions": 119}, {"train_sessions": 1261}, {"train_sessions": 252.5},
            {"test_sessions": 19}, {"test_sessions": 253}, {"holdout_sessions": 0},
            {"min_closed_cycles": 4}, {"min_closed_cycles": 501}, {"risk_free_rate_pct": float("nan")},
        ):
            with self.subTest(options=options), self.assertRaises(ValueError):
                ValidationSettings(**options)

    def test_chronological_test_folds_do_not_overlap_and_holdout_is_never_training(self):
        days = [bar["d"] for bar in make_bars(504)]
        folds, holdout, warnings = split_windows(days, ValidationSettings())
        self.assertEqual(len(folds), 3)
        self.assertFalse(warnings)
        for fold in folds:
            self.assertLess(fold["train_end"], fold["test_start"])
            self.assertLess(fold["test_end"], holdout["start"])
            self.assertEqual(days.index(fold["train_end"]) - days.index(fold["train_start"]) + 1, 252)
        self.assertLess(folds[0]["test_end"], folds[1]["test_start"])
        self.assertEqual(days.index(holdout["end"]) - days.index(holdout["start"]) + 1, 63)

    def test_short_range_is_reported_insufficient_instead_of_moving_dates(self):
        folds, holdout, warnings = split_windows([bar["d"] for bar in make_bars(30)], ValidationSettings())
        self.assertEqual(folds, [])
        self.assertIsNone(holdout)
        self.assertIn("至少需要", warnings[0])

    def test_short_tail_is_merged_without_discarding_data_or_overlapping_holdout(self):
        days = [bar["d"] for bar in make_bars(514)]
        folds, holdout, warnings = split_windows(days, ValidationSettings())
        self.assertEqual(len(folds), 3)
        self.assertEqual(folds[-1]["test_end"], days[-64])
        self.assertEqual(holdout["start"], days[-63])
        self.assertIn("并入", warnings[0])

    def test_oversized_fold_count_is_rejected_not_silently_truncated(self):
        days = [bar["d"] for bar in make_bars(800)]
        with self.assertRaisesRegex(ValueError, "超过 16 折"):
            split_windows(days, ValidationSettings(train_sessions=120, test_sessions=20, holdout_sessions=20))

    def test_consistent_is_a_research_status_only(self):
        result = assessment(*self._assessment_input(), ValidationSettings())
        self.assertEqual(result["status"], "consistent")
        self.assertEqual(result["validation_cycles"], 24)
        self.assertIn("不是统计显著性", result["reasons"][0])

    def test_each_normal_and_stress_fold_must_meet_sample_gate(self):
        for kind in ("test", "stress"):
            folds, holdout, coverage = self._assessment_input()
            folds[1][kind]["closed_cycles"] = 4
            with self.subTest(kind=kind):
                self.assertEqual(assessment(folds, holdout, coverage, ValidationSettings())["status"], "insufficient")

    def test_total_cycle_gate_and_holdout_gate_are_independent(self):
        self.assertEqual(assessment(*self._assessment_input(cycles=6), ValidationSettings())["status"], "insufficient")
        folds, holdout, coverage = self._assessment_input()
        holdout["stress"]["closed_cycles"] = 4
        self.assertEqual(assessment(folds, holdout, coverage, ValidationSettings())["status"], "insufficient")

    def test_incomplete_data_and_fewer_than_three_folds_prevent_consistency(self):
        folds, holdout, coverage = self._assessment_input()
        coverage[0]["complete"] = False
        self.assertEqual(assessment(folds, holdout, coverage, ValidationSettings())["status"], "insufficient")
        coverage[0]["complete"] = True
        self.assertEqual(assessment(folds[:2], holdout, coverage, ValidationSettings())["status"], "insufficient")
        self.assertEqual(assessment(folds, None, coverage, ValidationSettings())["status"], "insufficient")
        folds[0]["stress"]["complete"] = False
        self.assertEqual(assessment(folds, holdout, coverage, ValidationSettings())["status"], "insufficient")

    def test_nonpositive_excess_or_worse_holdout_drawdown_requires_review(self):
        for issue in ("majority", "stress", "holdout_excess", "holdout_drawdown"):
            folds, holdout, coverage = self._assessment_input()
            if issue == "majority":
                folds[0]["test"]["excess_return_pct"] = -1
                folds[1]["test"]["excess_return_pct"] = -1
            elif issue == "stress":
                folds[0]["stress"]["excess_return_pct"] = 0
            elif issue == "holdout_excess":
                holdout["test"]["excess_return_pct"] = -1
            else:
                holdout["stress"]["max_drawdown_pct"] = 9
            with self.subTest(issue=issue):
                self.assertEqual(assessment(folds, holdout, coverage, ValidationSettings())["status"], "needs_review")

    def test_validation_fees_include_all_executions_and_incomplete_returns_stay_null(self):
        payload = {
            "complete": True, "compare": [
                {"label": "按规则买卖", "return_pct": 3, "max_drawdown_pct": 1},
                {"label": "同一批标的买入不动", "return_pct": 2, "max_drawdown_pct": 2},
            ], "cost": {"commission": 5, "total_fees": 7}, "closed_cycles": 4,
        }
        metrics = evaluation_metrics(payload)
        self.assertEqual(metrics["fees"], 7)
        self.assertEqual(metrics["excess_return_pct"], 1)
        payload["complete"] = False
        metrics = evaluation_metrics(payload)
        self.assertFalse(metrics["complete"])
        self.assertIsNone(metrics["return_pct"])
        self.assertIsNone(metrics["baseline_return_pct"])
        self.assertIsNone(metrics["excess_return_pct"])

    def test_all_windows_reuse_identical_snapshot_and_never_refetch_providers(self):
        snapshot = make_snapshot()
        calls = []

        def replay(db, market, start, end, **options):
            calls.append((start, end, options))
            return {"complete": True, "compare": [
                {"label": "按规则买卖", "return_pct": 3, "max_drawdown_pct": 1},
                {"label": "同一批标的买入不动", "return_pct": 2, "max_drawdown_pct": 2},
            ], "closed_cycles": 8}

        with (
            patch.object(backtest_validation, "freeze_backtest_data", return_value=snapshot) as freeze,
            patch.object(backtest_validation, "run_book_backtest", side_effect=replay),
            patch.object(ak_backtest, "_backtest_bars", side_effect=AssertionError("provider refetch")),
        ):
            result = backtest_validation.run_rolling_validation(self.db, "us", snapshot.start, snapshot.end)
        self.assertEqual(len(calls), 11)
        self.assertEqual(freeze.call_count, 1)
        self.assertFalse(freeze.call_args.kwargs["include_index"])
        for start, end, options in calls:
            self.assertIs(options["snapshot"], snapshot)
            self.assertFalse(options["use_cache"])
            self.assertFalse(options["include_index"])
            self.assertEqual(options["options"].execution, "next_open")
            self.assertLessEqual(end, snapshot.end)
        self.assertEqual(sum(options["options"].slippage_multiplier == 2 for start, end, options in calls), 4)
        self.assertEqual(result["data_version"], snapshot.data_version)
        self.assertEqual(BacktestValidationResponse.model_validate(result).summary.status, "consistent")

    def test_freeze_reads_each_owned_symbol_once_and_freezes_capital_across_real_aggregation(self):
        bars = make_bars()
        self.db.add(Trade(symbol="NASDAQ:INTC", side="Buy", qty=1, closing_time=datetime(2023, 1, 3)))
        self.db.commit()
        capitals = []

        def replay(db, symbol, name, market, start, end, cash, mood, **options):
            capitals.append((cash, options["risk_base"]))
            days = [bar["d"] for bar in options["frozen_bars"] if start.isoformat() <= bar["d"] <= end.isoformat()]
            return {
                "symbol": symbol, "name": name, "cash": cash, "end_value": cash * 1.02,
                "trades": [], "curve": {day: cash * 1.02 for day in days}, "closes": {},
                "hold_curve": {day: cash * 1.01 for day in days}, "cycles": [], "total_fees": 2,
            }

        with (
            patch("app.services.market_bars.last_session", return_value=date.fromisoformat(bars[-1]["d"])),
            patch.object(ak_backtest, "_backtest_bars", return_value=bars) as provider,
            patch.object(ak_backtest, "_one", side_effect=replay),
        ):
            result = backtest_validation.run_rolling_validation(self.db, "us", date.fromisoformat(bars[120]["d"]), date.fromisoformat(bars[-1]["d"]))
        provider.assert_called_once()
        self.assertEqual(provider.call_args.args[1], "NASDAQ:INTC")
        self.assertEqual(len(capitals), 11)
        self.assertEqual(set(capitals), {(24000, 30000)})
        self.assertEqual(len(result["coverage"]), 1)
        self.assertFalse(ak_backtest._cache)
        self.assertEqual(result["summary"]["status"], "insufficient")

    def test_missing_asset_capital_and_missing_curves_do_not_become_idle_cash(self):
        snapshot = make_snapshot(125)

        def replay(*arguments, **options):
            return {"symbol": "NASDAQ:INTC", "cash": 24000, "end_value": 25000,
                    "trades": [], "curve": {}, "closes": {}, "hold_curve": {}, "cycles": []}

        with patch.object(ak_backtest, "_one", side_effect=replay):
            report = ak_backtest.run_book_backtest(self.db, "us", snapshot=snapshot, use_cache=False, include_index=False)
        self.assertFalse(report["complete"])
        self.assertIsNone(report["end_value"])
        self.assertIsNone(report["pnl"])
        self.assertIsNone(report["return_pct"])
        self.assertEqual(report["compare"], [])
        self.assertEqual(report["idle_cash"], 6000)

    def test_engine_budget_is_rejected_before_evaluations_without_dropping_symbols(self):
        snapshot = make_snapshot()
        symbols = tuple(f"NASDAQ:STOCK{index}" for index in range(230))
        snapshot = replace(snapshot, symbols=symbols)
        with (
            patch.object(backtest_validation, "freeze_backtest_data", return_value=snapshot),
            patch.object(backtest_validation, "coverage_row", return_value={"complete": True, "warnings": []}),
            patch.object(backtest_validation, "run_book_backtest") as replay,
        ):
            with self.assertRaisesRegex(ValueError, "未裁剪股票池"):
                backtest_validation.run_rolling_validation(self.db, "us")
        replay.assert_not_called()

    def test_empty_ledger_never_fetches_market_or_etf_benchmarks(self):
        with patch.object(ak_backtest, "_backtest_bars") as provider:
            result = backtest_validation.run_rolling_validation(self.db, "us")
        provider.assert_not_called()
        self.assertEqual(result["folds"], [])
        self.assertIsNone(result["holdout"])
        self.assertEqual(result["summary"]["status"], "insufficient")

    def test_freeze_caps_future_dates_and_preserves_the_requested_range(self):
        bars = make_bars(125)
        through = date.fromisoformat(bars[-1]["d"])
        self.db.add(Trade(symbol="NASDAQ:INTC", side="Buy", qty=1, closing_time=datetime(2023, 1, 3)))
        self.db.commit()
        with (
            patch("app.services.market_bars.last_session", return_value=through),
            patch.object(ak_backtest, "_backtest_bars", return_value=[*bars, {"d": "2099-01-01"}]),
        ):
            snapshot = ak_backtest.freeze_backtest_data(self.db, "us", end=date(2099, 1, 1), include_index=False)
        self.assertEqual(snapshot.end, through)
        self.assertEqual(snapshot.requested_end, date(2099, 1, 1))
        self.assertEqual(len(snapshot.histories["NASDAQ:INTC"]), 125)
        self.assertTrue(coverage_row(snapshot, "NASDAQ:INTC", snapshot.start, snapshot.end)["complete"])
        with patch("app.services.market_bars.last_session", return_value=through), self.assertRaises(ValueError):
            ak_backtest.freeze_backtest_data(self.db, "us", start=date(2099, 1, 1))

    def test_real_engine_rolling_replay_completes_normal_stress_and_holdout_without_provider_calls(self):
        from test_backtest_execution import forced_rules

        snapshot = make_snapshot()
        with (
            patch.object(backtest_validation, "freeze_backtest_data", return_value=snapshot) as freeze,
            patch.object(ak_backtest, "_backtest_bars", side_effect=AssertionError("provider refetch")),
            patch.object(ak_backtest, "_alpha_strategies", side_effect=forced_rules),
            patch.object(ak_backtest, "_fresh_sells", return_value=([], set())),
            patch.object(ak_backtest._Strategy, "_broken", return_value=""),
            patch.object(ak_backtest._Strategy, "_trail", return_value=""),
            patch.object(ak_backtest._Strategy, "_time_stop", side_effect=lambda rule, entry, close, held, atr: "测试离场" if held >= 2 else ""),
        ):
            result = backtest_validation.run_rolling_validation(self.db, "us", settings=ValidationSettings(min_closed_cycles=5))
        freeze.assert_called_once()
        self.assertEqual(len(result["folds"]), 3)
        self.assertIsNotNone(result["holdout"])
        metrics = [row for fold in result["folds"] for row in (fold["training"], fold["test"], fold["stress"])]
        metrics.extend([result["holdout"]["test"], result["holdout"]["stress"]])
        self.assertTrue(all(row["complete"] for row in metrics))
        self.assertTrue(all(row["fees"] > 0 for row in metrics))
        self.assertTrue(all(fold["test"]["closed_cycles"] >= 5 for fold in result["folds"]))
        self.assertEqual(result["summary"]["status"], "needs_review")
        self.assertEqual(BacktestValidationResponse.model_validate(result).summary.status, "needs_review")
        self.assertFalse(ak_backtest._cache)


if __name__ == "__main__":
    unittest.main()
