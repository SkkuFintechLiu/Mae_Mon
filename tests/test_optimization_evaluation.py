from copy import deepcopy
from datetime import date, timedelta
import json
import unittest
from unittest.mock import patch

from marketlab.optimization_evaluation import evaluate_hypothesis


SCENARIOS = [{"id": "primary", "slippage_bps": 5, "extra_entry_delay_sessions": 0},
             {"id": "cost_stress", "slippage_bps": 10, "extra_entry_delay_sessions": 0},
             {"id": "entry_delay_stress", "slippage_bps": 5, "extra_entry_delay_sessions": 1}]


def hypothesis(name="structure_failure_exit"):
    return {"name": name, "performance_use_permitted": False,
            "risk_contract": {"worst_fold_drawdown_ceiling": 0.2},
            "evaluation_contract": {"minimum_round_trips_per_fold": 1,
                                    "minimum_round_trips_per_symbol": 3,
                                    "development_folds": [[f"{year}-01-01", f"{year}-12-31"] for year in (2019, 2020, 2021)],
                                    "scenarios": deepcopy(SCENARIOS)}}


def cells(mechanism, returns=None, drawdown=0.1, count=1, *, rich=False):
    returns = returns or {scenario["id"]: 0.01 for scenario in SCENARIOS}
    result = []
    for scenario in SCENARIOS:
        for symbol in ("sh.510300", "sh.510500"):
            for year in (2019, 2020, 2021):
                trades, ledger, signals = [], [], []
                for index in range(count):
                    original = date(year, 1, 2) + timedelta(days=index * 8)
                    scheduled = original + timedelta(days=scenario["extra_entry_delay_sessions"])
                    entry, exit_ = scheduled + timedelta(days=1), scheduled + timedelta(days=3)
                    net = returns[scenario["id"]] * 100000 / count
                    entry_price = 100.05
                    exit_price = entry_price + (net + 2) / 100
                    raw = {"entry_signal_date": scheduled.isoformat(), "original_entry_signal_date": original.isoformat(),
                           "entry_date": entry.isoformat(), "exit_date": exit_.isoformat(), "entry_price": entry_price,
                           "exit_price": exit_price, "entry_reference_price": 100.0, "exit_reference_price": exit_price + 0.05,
                           "entry_commission": 1.0, "exit_commission": 1.0, "entry_slippage": 5.0, "exit_slippage": 5.0,
                           "quantity": 100, "reason": "synthetic_exit", "forced_liquidation": False,
                           "net_profit": net, "holding_days": 3, "total_cost": 12.0}
                    trades.append(raw)
                    signals.append({"original_signal_date": original.isoformat(), "scheduled_signal_date": scheduled.isoformat()})
                    ledger.append({"id": f"candidate:{symbol}:{year}:{index}", "source_index": index, "symbol": symbol,
                                   "entry_signal_date": scheduled.isoformat(), "original_entry_signal_date": original.isoformat(),
                                   "actual_entry_date": entry.isoformat(), "actual_exit_date": exit_.isoformat(),
                                   "entry_price": entry_price, "exit_price": exit_price, "quantity": 100,
                                   "reason": raw["reason"], "commission": 2.0, "slippage": 10.0,
                                   "net_price_pnl": net, "mfe_fraction_from_entry_fill": 0.03,
                                   "mae_fraction_from_entry_fill": -0.02})
                item = {"strategy_id": "synthetic:" + mechanism, "mechanism": mechanism, "scenario": scenario["id"],
                        "symbol": symbol, "fold": str(year), "execution": {"performed": True},
                        "metrics": {"validation_window": [f"{year}-01-01", f"{year}-12-31"], "round_trips": count,
                                    "price_return": returns[scenario["id"]] if count else 0.0,
                                    "max_drawdown": drawdown if count else 0.0,
                                    "total_cost": 12.0 * count, "gross_turnover": 2.0 * count}, "trades": trades}
                if rich:
                    item.update(trade_ledger=ledger, signal_ledger=signals, ledger_complete=True)
                result.append(item)
    return result


class OptimizationEvaluationTests(unittest.TestCase):
    def setUp(self):
        self.hyp = hypothesis()
        self.control = cells("breakout_only")
        self.baseline = deepcopy(self.control)
        self.candidate = cells("structure_failure_exit", {s["id"]: 0.02 for s in SCENARIOS}, rich=True)
        self.evidence = {"post_time_exit_net_continuation": {s["id"]: 0.01 for s in SCENARIOS}}

    def evaluate(self):
        return evaluate_hypothesis(self.hyp, self.candidate, self.control, self.baseline, self.evidence)

    def test_structure_support_requires_all_scenarios_and_never_claims_oos_or_acceptance(self):
        result = self.evaluate()
        self.assertEqual(result["status"], "DEVELOPMENT_SUPPORT")
        self.assertTrue(result["baseline_noninferiority_passed"])
        self.assertFalse(result["independent_validation"])
        self.assertFalse(result["acceptance_upgraded"])
        self.assertFalse(result["winner_claim_permitted"])
        self.assertFalse(result["performance_use_permitted"])
        self.assertEqual(result["performance_basis"], "not_authorized_performance_basis")
        self.assertEqual(result["new_backtests_performed_by_evaluator"], 0)
        self.assertTrue(result["controls_reused"])
        self.assertEqual(result["scenarios"]["primary"]["candidate"]["minimum_fold_round_trips"], 1)
        json.dumps(result, allow_nan=False)

    def test_structure_equality_and_nonpositive_continuation_reject(self):
        self.candidate = cells("structure_failure_exit", rich=True)
        result = self.evaluate()
        self.assertEqual(result["status"], "REJECTED")
        self.assertTrue(any("strictly higher" in reason for reason in result["reasons"]))
        self.candidate = cells("structure_failure_exit", {s["id"]: 0.02 for s in SCENARIOS}, rich=True)
        self.evidence["post_time_exit_net_continuation"]["cost_stress"] = 0
        self.assertEqual(self.evaluate()["status"], "REJECTED")

    def test_missing_or_ambiguous_continuation_is_inconclusive_not_assumed_support(self):
        self.evidence = {}
        result = self.evaluate()
        self.assertEqual(result["status"], "INCONCLUSIVE")
        self.assertFalse(result["mechanism_evidence_complete"])
        self.evidence = {"post_time_exit_net_continuation": {"primary": "ambiguous"}}
        self.assertEqual(self.evaluate()["status"], "INCONCLUSIVE")

    def test_rare_or_zero_trade_ledgers_are_valid_only_explicitly_complete_and_inconclusive(self):
        self.candidate = cells("structure_failure_exit", count=0, rich=True)
        result = self.evaluate()
        self.assertEqual(result["status"], "INCONCLUSIVE")
        self.assertFalse(result["sample_adequate"])
        self.assertTrue(any("below matched control" in reason for reason in result["reasons"]))
        del self.candidate[0]["signal_ledger"]
        self.assertEqual(self.evaluate()["status"], "INVALID")

    def test_missing_mfe_wrong_cost_raw_mismatch_or_unbound_signal_invalidates_entire_result(self):
        original = deepcopy(self.candidate)
        for mutation in (lambda c: c[0]["trade_ledger"][0].pop("mfe_fraction_from_entry_fill"),
                         lambda c: c[0]["trade_ledger"][0].update(mae_fraction_from_entry_fill=0.01),
                         lambda c: c[0]["trade_ledger"][0].update(commission=99),
                         lambda c: c[0].update(signal_ledger=[]),
                         lambda c: c[0]["trade_ledger"][0].update(actual_exit_date="2019-01-20"),
                         lambda c: c[0].update(ledger_complete=False)):
            self.candidate = deepcopy(original)
            mutation(self.candidate)
            with self.subTest(candidate=self.candidate[0]):
                self.assertEqual(self.evaluate()["status"], "INVALID")

    def test_sample_is_checked_per_fold_not_only_pooled_per_symbol(self):
        self.candidate = cells("structure_failure_exit", count=3, rich=True)
        zero = cells("structure_failure_exit", count=0, rich=True)[0]
        self.candidate[0] = zero
        result = self.evaluate()
        self.assertEqual(result["status"], "INCONCLUSIVE")
        self.assertGreaterEqual(result["scenarios"]["primary"]["candidate"]["round_trips_by_symbol"]["sh.510300"], 3)
        self.assertEqual(result["scenarios"]["primary"]["candidate"]["minimum_fold_round_trips"], 0)

    def test_drawdown_ceiling_and_control_drawdown_and_each_stress_scenario_are_gates(self):
        self.candidate = cells("structure_failure_exit", {"primary": 0.02, "cost_stress": 0.005, "entry_delay_stress": 0.02}, rich=True)
        result = self.evaluate()
        self.assertEqual(result["status"], "REJECTED")
        self.assertTrue(any("cost_stress" in reason for reason in result["reasons"]))
        self.candidate = cells("structure_failure_exit", {s["id"]: 0.02 for s in SCENARIOS}, drawdown=0.21, rich=True)
        self.control = cells("breakout_only", drawdown=0.3)
        self.assertTrue(any("20%" in reason for reason in self.evaluate()["reasons"]))

    def test_clock_uses_momentum_controls_and_reduced_primary_delay_gap(self):
        self.hyp = hypothesis("signal_anchored_exit_clock")
        self.control = cells("momentum_hysteresis", {"primary": 0.03, "cost_stress": 0.02, "entry_delay_stress": 0.01})
        self.candidate = cells("signal_anchored_exit_clock", {"primary": 0.03, "cost_stress": 0.02, "entry_delay_stress": 0.02}, rich=True)
        self.assertEqual(self.evaluate()["status"], "DEVELOPMENT_SUPPORT")
        self.candidate = cells("signal_anchored_exit_clock", {"primary": 0.04, "cost_stress": 0.02, "entry_delay_stress": 0.02}, rich=True)
        result = self.evaluate()
        self.assertEqual(result["status"], "REJECTED")
        self.assertTrue(any("deterioration" in reason for reason in result["reasons"]))
        self.candidate = cells("signal_anchored_exit_clock", {"primary": 0.03, "cost_stress": 0.02, "entry_delay_stress": 0.01}, rich=True)
        self.assertTrue(any("strictly improve" in reason for reason in self.evaluate()["reasons"]))

    def test_improving_a_losing_control_does_not_create_a_baseline_winner_claim(self):
        self.hyp = hypothesis("signal_anchored_exit_clock")
        self.control = cells("momentum_hysteresis", {"primary": -0.01, "cost_stress": -0.02, "entry_delay_stress": -0.03})
        self.candidate = cells("signal_anchored_exit_clock", {"primary": -0.01, "cost_stress": -0.02, "entry_delay_stress": -0.02}, rich=True)
        result = self.evaluate()
        self.assertEqual(result["status"], "DEVELOPMENT_SUPPORT")
        self.assertFalse(result["baseline_noninferiority_passed"])
        self.assertFalse(result["winner_claim_permitted"])

    def test_duplicate_cells_failed_execution_frozen_gate_changes_and_nonfinite_values_invalid(self):
        original = deepcopy(self.candidate)
        for mutation in (lambda: self.candidate.__setitem__(1, deepcopy(self.candidate[0])),
                         lambda: self.candidate[0]["execution"].update(performed=False),
                         lambda: self.candidate[0]["metrics"].update(price_return=float("nan")),
                         lambda: self.hyp["evaluation_contract"].update(minimum_round_trips_per_fold=0)):
            self.candidate, self.hyp = deepcopy(original), hypothesis()
            mutation()
            self.assertEqual(self.evaluate()["status"], "INVALID")

    def test_old_controls_need_no_rich_ledger_but_malformed_original_records_are_invalid(self):
        self.assertNotIn("trade_ledger", self.control[0])
        self.assertEqual(self.evaluate()["status"], "DEVELOPMENT_SUPPORT")
        self.control[0]["trades"][0].pop("entry_commission")
        self.assertEqual(self.evaluate()["status"], "INVALID")

    def test_runner_permission_labels_are_preserved_and_must_be_consistent(self):
        self.hyp.pop("performance_use_permitted")
        self.assertIsNone(self.evaluate()["performance_use_permitted"])
        for item in self.candidate:
            item["performance_use_permitted"] = False
        result = self.evaluate()
        self.assertFalse(result["performance_use_permitted"])
        self.assertEqual(result["status"], "DEVELOPMENT_SUPPORT")
        for item in self.candidate:
            item["performance_use_permitted"] = True
        self.assertTrue(self.evaluate()["performance_use_permitted"])
        self.hyp["performance_use_permitted"] = False
        self.assertFalse(self.evaluate()["performance_use_permitted"])
        self.candidate[0]["performance_use_permitted"] = False
        self.assertEqual(self.evaluate()["status"], "INVALID")

    def test_last_delayed_signal_without_a_scheduled_fold_session_is_not_a_missing_ledger(self):
        self.candidate[0]["signal_ledger"].append({"original_signal_date": "2019-12-31", "scheduled_signal_date": None})
        self.assertEqual(self.evaluate()["status"], "DEVELOPMENT_SUPPORT")

    def test_clock_equal_deterioration_cannot_pass_due_to_binary_subtraction_noise(self):
        self.hyp = hypothesis("signal_anchored_exit_clock")
        self.control = cells("momentum_hysteresis", {"primary": 0.02, "cost_stress": 0.02, "entry_delay_stress": 0.01})
        self.candidate = cells("signal_anchored_exit_clock", {"primary": 0.03, "cost_stress": 0.03, "entry_delay_stress": 0.02}, rich=True)
        result = self.evaluate()
        self.assertEqual(result["status"], "REJECTED")
        self.assertEqual(result["mechanism_prediction"]["candidate_primary_minus_delay"], 0.01)
        self.assertEqual(result["mechanism_prediction"]["control_primary_minus_delay"], 0.01)

    def test_closed_trade_metrics_reconcile_and_function_is_pure_without_io(self):
        inputs = deepcopy([self.hyp, self.candidate, self.control, self.baseline, self.evidence])
        with patch("builtins.open", side_effect=AssertionError("no file reads")), patch(
                "sqlite3.connect", side_effect=AssertionError("no DB")), patch(
                "marketlab.backtest.run_backtest", side_effect=AssertionError("no backtests")):
            self.assertEqual(self.evaluate()["status"], "DEVELOPMENT_SUPPORT")
        self.assertEqual(inputs, [self.hyp, self.candidate, self.control, self.baseline, self.evidence])
        self.candidate[0]["metrics"]["price_return"] += 0.01
        result = self.evaluate()
        self.assertEqual(result["status"], "INVALID")
        self.assertIn("closed-trade return", result["reasons"][0])


if __name__ == "__main__":
    unittest.main()
