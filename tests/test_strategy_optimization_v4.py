import math
import unittest
from datetime import date, timedelta

from marketlab.strategy_optimization_v4 import (
    BASE_GRID, DEFAULT_STATE, FAMILIES, MAX_BACKTESTS, MAX_CANDIDATES, SCOPE,
    DEFAULT_CONSENT, DEFAULT_GRANT, TASK_KIND, _candidate_specs, _permission,
    _validate_state_path, run_search,
)
from marketlab.research_permissions import PermissionManager


class StrategyOptimizationV4Tests(unittest.TestCase):
    def test_all_v4_cli_states_are_confined_to_a_dedicated_new_tree(self):
        self.assertEqual(_validate_state_path(DEFAULT_STATE), DEFAULT_STATE.resolve())
        with self.assertRaises(ValueError):
            _validate_state_path(DEFAULT_STATE.parent / "autonomous_research_v3_validation_20261025")
        with self.assertRaises(ValueError):
            _validate_state_path(DEFAULT_STATE.parent)

    def test_v4_permission_is_narrower_than_all_prior_selection_windows(self):
        manager = PermissionManager(DEFAULT_GRANT, DEFAULT_CONSENT)
        decision = _permission(manager)["decision"]
        self.assertTrue(decision["allowed"])
        self.assertEqual(decision["scope"]["windows"], [["2018-01-01", "2021-12-31"]])
        for window in (["2022-01-01", "2022-12-31"],
                       ["2023-01-01", "2023-12-31"],
                       ["2024-01-01", "2025-12-31"]):
            denied = manager.check({"name": TASK_KIND,
                                    "payload": {"symbols": SCOPE["symbols"], "windows": [window]}})
            self.assertFalse(denied["allowed"])

    def test_predeclared_candidate_space_is_finite_and_lineaged(self):
        candidates = _candidate_specs()
        self.assertEqual(len(candidates), MAX_CANDIDATES)
        self.assertEqual(MAX_BACKTESTS, 432)
        self.assertEqual({item["parameters"]["structure"] for item in candidates}, set(FAMILIES))
        baseline = next(item for item in candidates if item["parent_candidate_id"] is None)
        self.assertEqual(baseline["parameters"], {
            "structure": "breakout_only", "entry_lookback": 20, "exit_lookback": 10,
            "max_holding_days": 20, "trend_lookback": 0, "volatility_lookback": 0,
            "max_annualized_volatility": None})
        self.assertEqual(baseline["mutation"], [])
        self.assertIn("structure", next(item for item in candidates
                                         if item["parameters"]["structure"] == "trend_confirmed")["mutation"])
        self.assertEqual(len({item["candidate_id"] for item in candidates}), MAX_CANDIDATES)
        self.assertEqual(BASE_GRID["entry_lookback"], [20, 40])
        self.assertTrue(all(item["parent_candidate_id"] is None if item is baseline
                            else item["parent_candidate_id"] == baseline["candidate_id"]
                            for item in candidates))

    def test_search_runs_only_forward_development_folds_and_returns_lineage(self):
        start = date(2018, 1, 1)
        bars = []
        prior = 100.0
        for index in range(1461):
            close = 100 + index * 0.025 + 2 * math.sin(index / 18) + 0.7 * math.sin(index / 4)
            opening = prior
            bars.append({"date": (start + timedelta(days=index)).isoformat(),
                         "symbol": "sh.510300", "open": opening,
                         "high": max(opening, close) + 0.2,
                         "low": min(opening, close) - 0.2,
                         "close": close, "volume": 100000})
            prior = close
        bars_by_symbol = {symbol: [{**bar, "symbol": symbol} for bar in bars] for symbol in SCOPE["symbols"]}
        from marketlab.strategy_optimization_v4 import MAX_SECONDS
        plan = {"schema_version": 4, "plan_status": "frozen_before_market_performance",
                "scope": SCOPE, "search": {"base_grid": BASE_GRID, "structures": FAMILIES,
                                              "candidate_count": MAX_CANDIDATES,
                                              "backtest_cap": MAX_BACKTESTS},
                "resource_budget": {"max_seconds": MAX_SECONDS},
                "candidates": _candidate_specs()}
        result = run_search(plan, bars_by_symbol)
        self.assertEqual(result["candidate_count"], 72)
        self.assertEqual(result["backtest_count"], 432)
        self.assertEqual(result["folds"], [["2019-01-01", "2019-12-31"],
                                           ["2020-01-01", "2020-12-31"],
                                           ["2021-01-01", "2021-12-31"]])
        self.assertIn(result["selected_candidate_id"], {item["candidate_id"] for item in result["candidates"]})
        for candidate in result["candidates"]:
            self.assertTrue(all(fold["fold"] in {"2019", "2020", "2021"}
                                for fold in candidate["folds"]))
            self.assertEqual(len(candidate["folds"]), 6)
            self.assertIn(candidate["acceptance"], {"baseline_reference", "eligible", "rejected"})
            self.assertIn("failure_reasons", candidate)
        self.assertEqual(result["director"]["next_action"], "stop_budget_exhausted_no_new_window_authorized")
        self.assertFalse(result["selected"]["parameters"]["structure"] == "breakout_only"
                         and result["selected_candidate_id"] != result["baseline_candidate_id"])

    def test_pilot_summary_keeps_per_symbol_sample_counts(self):
        from marketlab.strategy_optimization_v4 import _pilot_summary
        cells = [{'metrics': {'price_return': 0.01, 'max_drawdown': 0.03, 'total_cost': 5,
                  'gross_turnover': 1, 'round_trips': 1, 'symbol': symbol}, 'trades': [{}]}
                 for symbol in SCOPE['symbols'] for _ in range(3)]
        summary = _pilot_summary(cells)
        self.assertEqual(summary['round_trips_by_symbol'], {symbol: 3 for symbol in SCOPE['symbols']})
        self.assertEqual(summary['minimum_fold_round_trips'], 1)
        self.assertEqual(summary['total_cost'], 30)
        self.assertEqual(summary['nonoverlapping_position_episodes'], 6)
        self.assertIsNone(summary['independent_observations'])

    def test_unapproved_protocol_cannot_start_market_pilot(self):
        import tempfile
        from pathlib import Path
        from marketlab.strategy_optimization_v4 import run_mechanism_pilot
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'unapproved.json'
            path.write_text('{}')
            with self.assertRaisesRegex(ValueError, 'single explicitly approved'):
                run_mechanism_pilot(path)


if __name__ == "__main__":
    unittest.main()
