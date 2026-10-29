from copy import deepcopy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from marketlab.trade_mechanism_research import reconstruct_ledger, exposure_difference
from marketlab.research_director_v2 import ResearchDirectorV2
from marketlab.strategy_registry import StrategyRegistry


class TradeMechanismResearchTests(unittest.TestCase):
    def fixture(self, forced=False):
        bars = [{"date": f"2019-01-0{i + 1}", "open": o, "close": c, "high": max(o, c) + 1,
                 "low": min(o, c) - 1} for i, (o, c) in enumerate([(100, 100), (100, 102), (103, 105), (110, 109)])]
        exit_price = 109 if forced else 110
        trade = {"entry_date": "2019-01-02", "exit_date": "2019-01-04", "quantity": 100,
                 "entry_price": 100, "exit_price": exit_price, "entry_commission": 1, "exit_commission": 1,
                 "entry_slippage": 0, "exit_slippage": 0, "forced_liquidation": forced}
        profit = 100 * (exit_price - 100) - 2
        cell = {"trades": [trade], "metrics": {"validation_window": ["2019-01-01", "2019-12-31"],
                "price_return": profit / 100000, "max_drawdown": 0}}
        return bars, cell

    def test_fixed_fill_reconstruction_and_no_double_counting(self):
        for forced in (False, True):
            bars, cell = self.fixture(forced)
            ledger = reconstruct_ledger(bars, cell)
            self.assertAlmostEqual(ledger["net_profit"], cell["metrics"]["price_return"] * 100000)
            self.assertEqual(ledger["intraday_exposed_sessions"], 3 if forced else 2)
            flat = deepcopy(cell)
            flat["trades"] = []
            flat["metrics"].update(price_return=0, max_drawdown=0)
            result = exposure_difference(ledger, reconstruct_ledger(bars, flat))
            self.assertAlmostEqual(sum(result["components"].values()), -ledger["net_profit"])
            self.assertFalse(result["causal_effect_identified"])

    def test_reconstruction_rejects_inconsistent_frozen_metric(self):
        bars, cell = self.fixture()
        cell["metrics"]["price_return"] += 0.01
        with self.assertRaises(AssertionError):
            reconstruct_ledger(bars, cell)

    def test_director_requires_actual_diagnostic_and_never_authorizes_search(self):
        director = ResearchDirectorV2()
        with self.assertRaises(ValueError):
            director.propose_trade_mechanisms({"backtest_count": 72})
        diagnostic = {"operation": "trade_mechanism_diagnostic", "backtest_count": 0, "new_search": False,
            "source_raw_result_sha256": "synthetic-source", "data_evidence": {"synthetic": {}},
            "data_fingerprints": {"synthetic": "not-real-data"}, "momentum_delay": {"pairs": [{}], "total_components": {"exit_price": -10}}}
        hypotheses = director.propose_trade_mechanisms(diagnostic)
        self.assertEqual(len(hypotheses), 2)
        for row in hypotheses:
            self.assertEqual(row["risk_contract"]["worst_fold_drawdown_ceiling"], 0.20)
            self.assertFalse(row["data_feasibility"]["independent_window_available"])
            self.assertFalse(row["data_feasibility"]["adapter_ready"])
            self.assertIn("No new backtests authorized", row["evaluation_contract"]["authorization"])
        self.assertIsNone(hypotheses[0]["parameters"]["fixed_time_exit"])
        self.assertIn("ORIGINAL", hypotheses[1]["parameters"]["time_exit"])

    def test_registry_diagnostics_separate_from_reproductions_and_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            registry = StrategyRegistry(root / "registry.sqlite3")
            registry.register({"strategy_id": "synthetic", "parent_strategy_id": None, "hypothesis": "fixture",
                "parameters": {}, "risk_contract": {"risk": "synthetic"}, "evaluation_contract": {"test": "synthetic"},
                "provenance": {"plan_sha256": "fixture", "raw_result_sha256": "fixture", "code_fingerprints": {"x": "fixture"}, "data_sha256": {"x": "fixture"}}})
            self.assertEqual(registry.diagnostics("synthetic"), [])
            source = root / "source.json"
            source.write_text(json.dumps({"cells": [{"strategy_id": "synthetic"}]}))
            source_sha = hashlib.sha256(source.read_bytes()).hexdigest()
            artifact = root / "diagnostic.json"
            artifact.write_text(json.dumps({"backtest_count": 0, "new_search": False, "strategy_ids": ["synthetic"],
                "source_raw_result_path": str(source), "source_raw_result_sha256": source_sha}))
            evidence = {"strategy_id": "synthetic", "operation": "trade_mechanism_diagnostic", "backtest_count": 0,
                "new_search": False, "artifact_path": str(artifact), "artifact_sha256": hashlib.sha256(artifact.read_bytes()).hexdigest(),
                "source_raw_result_sha256": source_sha}
            key = registry.record_diagnostic("synthetic", evidence)
            self.assertEqual(key, registry.record_diagnostic("synthetic", evidence))
            self.assertEqual(len(registry.diagnostics("synthetic")), 1)
            self.assertEqual(registry.get("synthetic")["reproduction_history"], [])
            self.assertEqual(registry.get("synthetic")["status"], "CANDIDATE")
            with self.assertRaises(ValueError):
                registry.record_diagnostic("synthetic", {**evidence, "backtest_count": 1})
            with self.assertRaises(ValueError):
                StrategyRegistry(registry.path, readonly=True).record_diagnostic("synthetic", evidence)
            artifact.write_text("{}")
            with self.assertRaisesRegex(ValueError, "hash"):
                registry.record_diagnostic("synthetic", evidence)


if __name__ == "__main__":
    unittest.main()
