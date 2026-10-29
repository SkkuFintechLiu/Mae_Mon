"""Only generated OHLCV and the actual execution engine; no market/data/SQLite IO."""
import copy
import json
import math
from statistics import pstdev
import unittest

from marketlab.nonbreakout_strategy import _synthetic_bars
from marketlab.trend_persistence import A7, A8, SPEC, run_prototype, verify_prototype


def fixture():
    return _synthetic_bars([100] * 63 + [101, 102, 103, 104, 100, 99, 100, 101])


class TrendPersistenceTests(unittest.TestCase):
    def test_synthetic_receipt_contract_and_json(self):
        receipt = verify_prototype()
        self.assertTrue(receipt["passed"])
        self.assertTrue(receipt["synthetic_only"])
        self.assertEqual(receipt["market_backtest_count"], 0)
        self.assertEqual(set(receipt["synthetic_opportunity_costs"]), {"primary", "cost_stress", "entry_delay_stress"})
        for metrics in receipt["synthetic_opportunity_costs"].values():
            self.assertAlmostEqual(metrics["passive_minus_strategy_net_profit"],
                                   metrics["fixed_control_net_profit"] - metrics["strategy_net_profit"])
        self.assertEqual(A7["entry_cash_fraction"], .50)
        self.assertEqual(A8["minimum_episodes_per_symbol"], 10)
        self.assertFalse(A8["market_gate_evaluated"])
        self.assertIn("not fill", SPEC["peak_anchor"])
        json.dumps(run_prototype(fixture()), allow_nan=False)

    def test_exact_return_sd_transition_and_episode_peak(self):
        bars = fixture()
        trace = run_prototype(bars)["prototype"]["signals"]
        self.assertFalse(any(row["entry_signal"] for row in trace[:63]))
        self.assertAlmostEqual(trace[63]["signed_return_63"], .01)
        self.assertTrue(trace[63]["entry_signal"])
        self.assertFalse(trace[64]["entry_signal"])
        returns = [bars[j]["close"] / bars[j-1]["close"] - 1 for j in range(48, 68)]
        self.assertEqual(trace[67]["daily_return_sd_20"], pstdev(returns))
        self.assertEqual(trace[67]["episode_peak_close"], 104)
        self.assertTrue(trace[67]["trailing_close_exit"])
        self.assertTrue(trace[67]["exit_signal"])
        self.assertTrue(trace[67]["episode_locked"])
        self.assertFalse(trace[68]["exit_signal"])
        self.assertTrue(trace[70]["entry_signal"])
        self.assertEqual(trace[70]["episode_peak_close"], 101)

    def test_engine_next_open_t_plus_one_lots_cash_costs(self):
        bars = fixture()
        original = copy.deepcopy(bars)
        result = run_prototype(bars)
        self.assertEqual(bars, original)
        trade = result["trades"][0]
        self.assertEqual(trade["entry_date"], bars[64]["date"])
        self.assertEqual(trade["entry_reference_price"], bars[64]["open"])
        self.assertEqual(trade["exit_date"], bars[68]["date"])
        self.assertEqual(trade["exit_reference_price"], bars[68]["open"])
        self.assertEqual(trade["reason"], "exit_signal")
        self.assertFalse(trade["forced_liquidation"])
        self.assertGreaterEqual(trade["holding_days"], 2)
        self.assertEqual(trade["quantity"] % 100, 0)
        self.assertLessEqual(trade["quantity"] * trade["entry_price"] + trade["entry_commission"], 50000)
        self.assertGreater(trade["total_cost"], 0)
        self.assertTrue(all(row["cash"] >= 0 for row in result["equity"]))
        changed = copy.deepcopy(bars)
        changed[64].update(close=99, high=200, low=90, volume=0)
        current = run_prototype(changed)["trades"][0]
        for key in ("entry_date", "entry_price", "quantity", "entry_commission"):
            self.assertEqual(current[key], trade[key])

    def test_both_arms_complete_trade_ledgers_and_exit_open_excursions(self):
        bars = fixture()
        result = run_prototype(bars)
        required = {"entry_signal_date", "original_entry_signal_date", "actual_entry_date",
                    "actual_exit_date", "exit_signal_date", "reason", "entry_price", "exit_price",
                    "total_cost", "commission", "slippage", "net_price_pnl",
                    "mfe_fraction_from_entry_fill", "mae_fraction_from_entry_fill",
                    "mfe_mae_last_observed_date", "exit_execution_phase", "forced_liquidation_close"}
        for arm in (result, result["fixed_control"]):
            self.assertTrue(arm["trades"])
            for trade in arm["trades"]:
                self.assertTrue(required <= trade.keys())
                self.assertAlmostEqual(trade["total_cost"], trade["commission"] + trade["slippage"])
                self.assertGreaterEqual(trade["mfe_fraction_from_entry_fill"], 0)
                self.assertLessEqual(trade["mae_fraction_from_entry_fill"], 0)
        trade = result["trades"][0]
        changed = copy.deepcopy(bars)
        changed[68].update(high=10000, low=.01, close=110)
        ordinary = run_prototype(changed)["trades"][0]
        self.assertEqual(ordinary, trade)
        self.assertEqual(trade["exit_execution_phase"], "open")
        self.assertEqual(trade["mfe_mae_last_observed_date"], bars[67]["date"])
        terminal = result["fixed_control"]["trades"][0]
        self.assertEqual(terminal["exit_execution_phase"], "close")
        self.assertTrue(terminal["forced_liquidation_close"])
        self.assertEqual(terminal["mfe_mae_last_observed_date"], bars[-1]["date"])
        changed = copy.deepcopy(bars)
        changed[-1].update(high=10000)
        terminal_changed = run_prototype(changed)["fixed_control"]["trades"][0]
        self.assertGreater(terminal_changed["mfe_fraction_from_entry_fill"], terminal["mfe_fraction_from_entry_fill"])

    def test_prefix_and_suffix_causality(self):
        bars = fixture()
        result = run_prototype(bars)
        changed = copy.deepcopy(bars)
        for row in changed[69:]:
            row.update(open=120, high=121, low=119, close=120)
        altered = run_prototype(changed)
        self.assertEqual(result["prototype"]["signals"][:69], altered["prototype"]["signals"][:69])
        self.assertEqual(result["equity"][:69], altered["equity"][:69])
        self.assertEqual(result["trades"][0], altered["trades"][0])
        for end in range(63, len(bars)):
            prefix = run_prototype(bars[:end])
            self.assertEqual(prefix["config"], result["config"])
            self.assertEqual(prefix["prototype"]["signals"], result["prototype"]["signals"][:end])
            # Terminal close is valuation, not a causal executable fill.
            self.assertEqual(prefix["equity"][:-1], result["equity"][:end-1])

    def test_no_breakout_prior_low_or_twenty_session_cap(self):
        bars = _synthetic_bars([100] * 63 + [101 + i * .1 for i in range(45)])
        result = run_prototype(bars)
        trade = result["trades"][0]
        self.assertGreater(trade["holding_days"], 20)
        self.assertEqual(trade["reason"], "end_of_data")
        self.assertTrue(trade["forced_liquidation"])
        self.assertGreater(result["config"]["max_holding_days"], len(bars))
        # Below every prior-10 low, but not below the independent volatility stop.
        whipsaw = _synthetic_bars([100] * 63 + [101] + [104, 102] * 7 + [101, 102, 103])
        self.assertLess(whipsaw[78]["close"], min(row["low"] for row in whipsaw[68:78]))
        independent = run_prototype(whipsaw)
        self.assertFalse(independent["prototype"]["signals"][78]["exit_signal"])
        self.assertEqual(independent["trades"][0]["reason"], "end_of_data")

    def test_negative_return_and_blocked_exit_retry(self):
        bars = _synthetic_bars([100] * 63 + [101, 99, 99, 99, 99])
        result = run_prototype(bars)
        trace = result["prototype"]["signals"]
        self.assertTrue(trace[64]["negative_return_exit"])
        self.assertTrue(trace[64]["exit_signal"])
        self.assertEqual(result["trades"][0]["holding_days"], 2)
        bars[65].update(open=80, low=79)
        trade = run_prototype(bars)["trades"][0]
        self.assertEqual(trade["exit_signal_date"], bars[64]["date"])
        self.assertEqual(trade["exit_date"], bars[66]["date"])
        blocked_entry = fixture()
        blocked_entry[64].update(open=120, high=121)
        self.assertFalse(run_prototype(blocked_entry)["trades"])

    def test_cost_delay_samecap_control_and_opportunity_cost_only(self):
        bars = fixture()
        primary = run_prototype(bars)
        stressed = run_prototype(bars, scenario="cost_stress")
        delayed = run_prototype(bars, scenario="entry_delay_stress")
        self.assertGreater(stressed["metrics"]["total_cost"], primary["metrics"]["total_cost"])
        self.assertEqual(delayed["trades"][0]["entry_date"], bars[65]["date"])
        self.assertEqual(delayed["fixed_control"]["trades"][0]["entry_date"], bars[65]["date"])
        self.assertEqual(delayed["metrics"]["benchmark"]["eligible_start_date"], bars[65]["date"])
        for arm in (primary, stressed, delayed):
            self.assertEqual(arm["fixed_control"]["config"], arm["config"])
            self.assertEqual(arm["metrics"]["benchmark"]["net_profit"], arm["fixed_control"]["metrics"]["net_profit"])
            self.assertEqual([p["benchmark_equity"] for p in arm["equity"]],
                             [p["equity"] for p in arm["fixed_control"]["equity"]])
        self.assertGreater(stressed["fixed_control"]["metrics"]["total_cost"], primary["fixed_control"]["metrics"]["total_cost"])
        for other in (stressed, delayed):
            self.assertEqual(other["prototype"]["signals"], primary["prototype"]["signals"])
        benchmark = primary["metrics"]["benchmark"]
        self.assertEqual(benchmark["trades"][0]["entry_date"], bars[64]["date"])
        control = benchmark["trades"][0]
        self.assertLessEqual(control["quantity"] * control["entry_price"] + control["entry_commission"], 50000)
        report = primary["prototype"]["opportunity_cost"]
        self.assertFalse(report["return_improvement_claim"])
        self.assertEqual(report["passive_minus_strategy_net_profit"], benchmark["net_profit"] - primary["metrics"]["net_profit"])
        invalidated = _synthetic_bars([100] * 63 + [101, 99, 99, 99, 99])
        self.assertFalse(run_prototype(invalidated, scenario="entry_delay_stress")["trades"])

    def test_warmup_zero_sd_and_terminal(self):
        for bars in ([], _synthetic_bars([100] * 10), _synthetic_bars([100] * 80)):
            self.assertFalse(run_prototype(bars)["trades"])
        bars = fixture()
        self.assertFalse(run_prototype(bars, evaluation_start="2099-01-01")["trades"])
        self.assertFalse(run_prototype(bars[:65])["trades"])
        terminal = run_prototype(bars[:66])["trades"][0]
        self.assertTrue(terminal["forced_liquidation"])
        self.assertEqual(terminal["reason"], "end_of_data")
        later = run_prototype(bars, evaluation_start=bars[64]["date"])
        self.assertFalse(later["trades"])

    def test_invalid_data_and_inputs(self):
        bars = fixture()
        cases = [None, {}, [None], list(reversed(bars)), bars + [bars[-1]]]
        for key, value in (("close", math.nan), ("open", math.inf), ("volume", -1),
                           ("low", 200), ("close", True), ("date", "20180101")):
            cases.append([{**bars[0], key: value}])
        for rows in cases:
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                run_prototype(rows)
        for start in (True, 1, "20180101", "2018-02-30", ""):
            with self.subTest(start=start), self.assertRaises(ValueError):
                run_prototype(bars, evaluation_start=start)
        for scenario in (None, True, {}, "search"):
            with self.subTest(scenario=scenario), self.assertRaises(ValueError):
                run_prototype(bars, scenario=scenario)
