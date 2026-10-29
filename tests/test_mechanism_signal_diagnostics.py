from datetime import date, timedelta
import json
import unittest
from unittest.mock import patch

from marketlab.mechanism_signal_diagnostics import diagnose_signals, _trace
from marketlab.research_mechanisms import signals


def bars(closes):
    values = [100.0] * 61 + closes
    return [{"date": (date(2018, 11, 1) + timedelta(days=i)).isoformat(),
             "symbol": "sh.510300", "open": close, "high": close + 0.2,
             "low": close - 0.2, "close": close, "volume": 100000}
            for i, close in enumerate(values)]


def cell(mechanism, scenario="primary", trades=None):
    trades = trades or []
    return {"symbol": "sh.510300", "fold": "2019", "mechanism": mechanism,
            "scenario": scenario, "strategy_id": mechanism,
            "execution": {"performed": True}, "trades": trades,
            "metrics": {"round_trips": len(trades), "validation_window": ["2019-01-01", "2019-12-31"]}}


def trade(signal, entry, exit_day, *, profit=10, cost=2, reference=109):
    return {"entry_signal_date": signal, "entry_date": entry, "exit_date": exit_day,
            "entry_reference_price": reference, "exit_reference_price": reference + (profit + cost) / 100,
            "quantity": 100, "net_profit": profit, "total_cost": cost,
            "holding_days": (date.fromisoformat(exit_day) - date.fromisoformat(entry)).days + 1}


class MechanismSignalDiagnosticsTests(unittest.TestCase):
    def test_trace_matches_all_frozen_paths_and_prewarm_never_advances_state(self):
        cases = {"breakout_retest_reclaim": [102, 100.4, 103, 103, 103],
                 "range_downside_reclaim": [98, 99, 101, 100, 100],
                 "momentum_hysteresis": [106, 107, 108, 109, 100, 106, 107, 108]}
        for name, closes in cases.items():
            with self.subTest(name=name):
                rows = bars(closes)
                trace, events = _trace(rows, name, "2019-01-01")
                self.assertEqual([row["signal"] for row in trace], signals(rows, name, evaluation_start="2019-01-01"))
                self.assertFalse(any(row["signal"] for row in trace[:61]))
                self.assertTrue(all(row["prewarm_state_advanced"] is False for row in trace[:61]))
                self.assertTrue(events)
        rows = bars([106, 107, 108, 109, 110])
        trace, _ = _trace(rows, "momentum_hysteresis", "2019-01-03")
        self.assertEqual([row["date"] for row in trace if row["signal"]], ["2019-01-05"])
        self.assertEqual(trace[63]["consecutive_before"], 0)

    def test_trace_refuses_drift_from_the_frozen_signal_implementation(self):
        rows = bars([106, 107, 108, 109])
        with patch("marketlab.mechanism_signal_diagnostics.signals", return_value=[False] * len(rows)):
            with self.assertRaisesRegex(ValueError, "trace diverges"):
                diagnose_signals(rows, [cell("momentum_hysteresis")])

    def test_momentum_wait_rearm_and_delayed_trades_pair_by_original_signal(self):
        rows = bars([106, 107, 108, 109, 110, 100, 106, 107, 108, 109, 110])
        primary = trade("2019-01-03", "2019-01-04", "2019-01-08")
        delayed = trade("2019-01-04", "2019-01-05", "2019-01-09", profit=8, cost=3, reference=110)
        result = diagnose_signals(rows, [cell("momentum_hysteresis", trades=[primary]),
                                          cell("momentum_hysteresis", "entry_delay_stress", [delayed])])
        fold = result["folds"]["2019"]
        pair = fold["strict_origin_signal_scenario_pairs"]["momentum_hysteresis"]["entry_delay_stress"][0]
        self.assertEqual(pair["origin_signal_date"], "2019-01-03")
        self.assertTrue(pair["matched"])
        self.assertEqual(pair["scenario"]["scheduled_signal_date"], "2019-01-04")
        self.assertEqual(pair["scenario"]["signal_to_entry_sessions"], 2)
        self.assertEqual(pair["differences_scenario_minus_primary"]["net_profit"], -2)
        self.assertEqual(pair["differences_scenario_minus_primary"]["total_cost"], 1)
        identity = pair["symmetric_midpoint_accounting"]
        self.assertTrue(identity["identity_verified"])
        self.assertAlmostEqual(identity["entry_reference_effect"], -100)
        self.assertAlmostEqual(identity["exit_reference_effect"], 99)
        self.assertEqual(identity["entry_clock_shift_sessions"], 1)
        self.assertEqual(identity["exit_clock_shift_sessions"], 1)
        self.assertEqual(result["scenario_pair_accounting"]["momentum_hysteresis"]["entry_delay_stress"]["paired_net_profit_difference"], -2)
        momentum = fold["mechanisms"]["momentum_hysteresis"]
        confirmed = [row for row in momentum["daily_trace"] if row["signal"]]
        self.assertEqual([row["date"] for row in confirmed], ["2019-01-03", "2019-01-09"])
        self.assertEqual(confirmed[0]["confirmation_sessions"], 2)
        self.assertAlmostEqual(confirmed[0]["confirmation_price_move"], 108 / 106 - 1)
        self.assertIn({"event": "rearmed", "date": "2019-01-06"}, momentum["events"])

    def test_same_trade_order_never_substitutes_for_signal_matching(self):
        rows = bars([106, 107, 108, 100, 106, 107, 108, 110, 111, 112])
        primary = trade("2019-01-03", "2019-01-04", "2019-01-05")
        delayed = trade("2019-01-08", "2019-01-09", "2019-01-10")
        result = diagnose_signals(rows, [cell("momentum_hysteresis", trades=[primary]),
                                          cell("momentum_hysteresis", "entry_delay_stress", [delayed])])
        pairs = result["folds"]["2019"]["strict_origin_signal_scenario_pairs"]["momentum_hysteresis"]["entry_delay_stress"]
        self.assertEqual(len(pairs), 2)
        self.assertTrue(all(not pair["matched"] for pair in pairs))
        self.assertEqual([pair["origin_signal_date"] for pair in pairs], ["2019-01-03", "2019-01-07"])

    def test_range_zero_transactions_is_explained_by_frozen_regime_cancellation(self):
        result = diagnose_signals(bars([94, 94, 94, 94, 94, 100]), [cell("range_downside_reclaim")])
        range_result = result["folds"]["2019"]["mechanisms"]["range_downside_reclaim"]
        self.assertEqual(range_result["counts"]["signals"], 0)
        self.assertEqual(range_result["counts"]["events"]["downside_started"], 1)
        cancelled = next(event for event in range_result["events"] if event["event"] == "cancelled")
        self.assertEqual(cancelled["reasons"], ["current_regime_outside_5pct"])
        self.assertEqual(result["range_primary_trade_count"], 0)
        self.assertGreater(range_result["counts"]["prior_regime_blocked"], 0)
        self.assertEqual(range_result["scenarios"]["primary"]["disposition_counts"], {})

    def test_actual_baseline_winner_is_labelled_no_same_day_confirmation_not_causal(self):
        rows = bars([102, 100.4, 103, 104, 105, 99, 98, 98])
        baseline = trade("2019-01-01", "2019-01-02", "2019-01-05", profit=12, reference=100.4)
        retest = trade("2019-01-03", "2019-01-04", "2019-01-06", profit=-4, reference=104)
        loss = trade("2019-01-05", "2019-01-06", "2019-01-08", profit=-8, reference=99)
        result = diagnose_signals(rows, [cell("breakout_only", trades=[baseline, loss]), cell("breakout_retest_reclaim", trades=[retest])])
        observation = result["folds"]["2019"]["baseline_signal_observations"][0]
        self.assertEqual(observation["recorded_baseline_outcome"], "profit")
        link = observation["mechanisms"]["breakout_retest_reclaim"]
        self.assertFalse(link["same_day_signal"])
        self.assertTrue(link["baseline_trade_absent_same_day_signal"])
        self.assertEqual(link["related_confirmations_from_this_event"], ["2019-01-03"])
        self.assertFalse(observation["trend_censored_at_fold_end"])
        self.assertEqual(observation["first_close_below_previous_10_lows_date"], "2019-01-06")
        self.assertIn("not causal", " ".join(result["limitations"]))
        outcomes = result["folds"]["2019"]["baseline_trade_filter_summary"]["breakout_retest_reclaim"]
        self.assertEqual(outcomes["absent_same_day_recorded_outcomes"], {"profit": 1, "loss": 1})
        self.assertEqual(outcomes["absent_same_day_recorded_net_profit_sum"], 4)

    def test_range_primary_counts_do_not_double_count_stress_scenarios(self):
        rows = bars([98, 99, 101, 100, 101, 102])
        recorded = trade("2019-01-03", "2019-01-04", "2019-01-05", reference=100)
        delayed = trade("2019-01-04", "2019-01-05", "2019-01-06", reference=101)
        result = diagnose_signals(rows, [cell("range_downside_reclaim", trades=[recorded]),
                                          cell("range_downside_reclaim", "cost_stress", [recorded]),
                                          cell("range_downside_reclaim", "entry_delay_stress", [delayed])])
        self.assertEqual(result["range_primary_trade_count"], 1)
        self.assertEqual([row["trade_count"] for row in result["range_trade_distribution"]], [1, 1, 1])
        json.dumps(result, allow_nan=False)

    def test_diagnostics_perform_no_engine_io_search_or_database_operations(self):
        rows, cells = bars([106, 107, 108, 100]), [cell("momentum_hysteresis")]
        with patch("marketlab.backtest.run_backtest", side_effect=AssertionError("no engine")), patch(
                "builtins.open", side_effect=AssertionError("no file IO")), patch(
                "sqlite3.connect", side_effect=AssertionError("no database")):
            result = diagnose_signals(rows, cells)
        self.assertEqual(result["execution"]["backtests_performed"], 0)
        self.assertFalse(result["execution"]["parameter_search"])
        self.assertFalse(result["execution"]["database_writes"])

    def test_baseline_delay_can_recover_a_pre_window_original_close_signal(self):
        rows = bars([102, 103, 104, 105])
        rows[60].update(open=101, high=101.2, low=100.8, close=101)
        delayed = trade("2019-01-01", "2019-01-02", "2019-01-03", reference=103)
        result = diagnose_signals(rows, [cell("breakout_only", "entry_delay_stress", [delayed])])
        recorded = result["folds"]["2019"]["mechanisms"]["breakout_only"]["scenarios"]["entry_delay_stress"]["trades"][0]
        self.assertEqual(recorded["origin_signal_date"], "2018-12-31")
        self.assertTrue(recorded["origin_before_fold"])
        self.assertEqual(recorded["signal_to_entry_sessions"], 2)

    def test_accounting_identity_includes_quantity_effect_and_rejects_corrupt_pnl(self):
        rows = bars([106, 107, 108, 109, 110, 111, 112, 113, 114])
        primary = trade("2019-01-03", "2019-01-04", "2019-01-07", reference=109)
        delayed = trade("2019-01-04", "2019-01-05", "2019-01-08", reference=110)
        delayed.update(quantity=200, exit_reference_price=112, net_profit=398)
        result = diagnose_signals(rows, [cell("momentum_hysteresis", trades=[primary]),
                                          cell("momentum_hysteresis", "entry_delay_stress", [delayed])])
        pair = result["folds"]["2019"]["strict_origin_signal_scenario_pairs"]["momentum_hysteresis"]["entry_delay_stress"][0]
        identity = pair["symmetric_midpoint_accounting"]
        self.assertGreater(identity["quantity_effect"], 0)
        self.assertAlmostEqual(sum(identity[key] for key in ("entry_reference_effect", "exit_reference_effect", "quantity_effect", "cost_effect")), 388)
        delayed["net_profit"] += 100
        with self.assertRaisesRegex(ValueError, "accounting identity"):
            diagnose_signals(rows, [cell("momentum_hysteresis", trades=[primary]), cell("momentum_hysteresis", "entry_delay_stress", [delayed])])

    def test_recorded_date_without_original_signal_and_invalid_scope_are_rejected(self):
        rows = bars([106, 107, 108, 109, 110])
        bad = cell("momentum_hysteresis", trades=[trade("2019-01-02", "2019-01-03", "2019-01-05")])
        with self.assertRaisesRegex(ValueError, "original close-time signal"):
            diagnose_signals(rows, [bad])
        with self.assertRaisesRegex(ValueError, "unique"):
            diagnose_signals(rows, [cell("momentum_hysteresis"), cell("momentum_hysteresis")])
        with self.assertRaisesRegex(ValueError, "one symbol"):
            diagnose_signals(rows, [{**cell("momentum_hysteresis"), "symbol": "sh.510500"}])


if __name__ == "__main__":
    unittest.main()
