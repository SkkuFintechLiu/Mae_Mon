"""Only generated OHLCV: no market files, network, authorization, or budget use."""
import copy
import json
import math
import unittest

from marketlab.backtest import run_backtest
from marketlab.nonbreakout_strategy import SPEC, _synthetic_bars, run_prototype, verify_prototype


def fixture(tail=(96, 96, 101, 101, 101, 101)):
    return _synthetic_bars([100 + i % 2 for i in range(60)] + list(tail))


class NonbreakoutPrototypeTests(unittest.TestCase):
    def test_verification_nonempty_and_json_safe(self):
        receipt = verify_prototype()
        self.assertTrue(receipt["passed"])
        self.assertTrue(receipt["synthetic_only"])
        self.assertEqual(receipt["market_backtest_count"], 0)
        self.assertTrue(receipt["checks"])
        self.assertTrue({"mechanism", "hypothesis", "falsification", "data", "costs"} <= SPEC.keys())
        json.dumps(run_prototype(fixture()), allow_nan=False)

    def test_exact_past_statistics_and_weak_trend_gate(self):
        bars = fixture()
        result = run_prototype(bars)
        trace = result["prototype"]["signals"]
        self.assertFalse(any(row["entry_signal"] for row in trace[:60]))
        self.assertEqual(trace[60]["prior_mean"], 100.5)
        self.assertEqual(trace[60]["prior_population_sd"], 0.5)
        self.assertEqual(trace[60]["segment_mean_change"], 0)
        self.assertTrue(trace[60]["entry_signal"])
        self.assertTrue(run_prototype(fixture((99.5, 100, 101)))["prototype"]["signals"][60]["entry_signal"])
        self.assertFalse(run_prototype(fixture((99.6, 100, 101)))["prototype"]["signals"][60]["entry_signal"])
        # Strong downtrend would also be oversold, but must not enter.
        trending = _synthetic_bars([120 + i % 2 for i in range(30)] +
                                  [100 + i % 2 for i in range(30)] + [96, 96, 101, 101])
        self.assertFalse(run_prototype(trending)["prototype"]["signals"][60]["entry_signal"])
        # A constant window has no statistically defined deviation event.
        constant = _synthetic_bars([100] * 60 + [96, 96, 100, 100])
        self.assertFalse(run_prototype(constant)["prototype"]["signals"][60]["entry_signal"])
        self.assertEqual(run_prototype(_synthetic_bars([100] * 80))["trades"], [])

    def test_mean_exit_next_open_costs_lots_and_entry_budget(self):
        bars = fixture()
        original = copy.deepcopy(bars)
        result = run_prototype(bars)
        self.assertEqual(bars, original)
        trade = result["trades"][0]
        self.assertEqual(trade["entry_signal_date"], bars[60]["date"])
        self.assertEqual(trade["entry_date"], bars[61]["date"])
        self.assertEqual(trade["exit_signal_date"], bars[62]["date"])
        self.assertEqual(trade["exit_date"], bars[63]["date"])
        self.assertEqual(trade["reason"], "exit_signal")
        self.assertEqual(trade["entry_reference_price"], bars[61]["open"])
        self.assertEqual(trade["exit_reference_price"], bars[63]["open"])
        self.assertEqual(trade["quantity"] % 100, 0)
        self.assertLessEqual(trade["quantity"] * trade["entry_price"] + trade["entry_commission"], 30000)
        self.assertGreater(trade["entry_price"], trade["entry_reference_price"])
        self.assertLess(trade["exit_price"], trade["exit_reference_price"])
        self.assertGreater(trade["total_cost"], 0)
        self.assertTrue(all(point["cash"] >= 0 for point in result["equity"]))
        self.assertAlmostEqual(result["metrics"]["net_profit"], sum(t["net_profit"] for t in result["trades"]))
        self.assertEqual(result["config"]["reserve_ratio"], .70)

    def test_stop_is_entry_relative_next_open_and_t_plus_one(self):
        bars = fixture((96, 92, 91, 91, 91, 91))
        bars[61].update(open=96, high=96.5, low=91.5)
        trade = run_prototype(bars)["trades"][0]
        self.assertEqual(trade["reason"], "close_stop")
        self.assertEqual(trade["exit_signal_date"], bars[61]["date"])
        self.assertEqual(trade["exit_date"], bars[62]["date"])
        self.assertEqual(trade["holding_days"], 2)
        self.assertLess(trade["exit_reference_price"], trade["entry_price"] * .97)

    def test_five_session_cap_and_no_hidden_ten_low(self):
        # 95 is below every prior low at t=62, but above entry stop and below mean.
        bars = fixture((96, 96, 95, 95, 95, 95, 95, 95))
        trade = run_prototype(bars)["trades"][0]
        self.assertEqual(trade["reason"], "max_holding_days")
        self.assertEqual(trade["entry_date"], bars[61]["date"])
        self.assertEqual(trade["exit_signal_date"], bars[64]["date"])
        self.assertEqual(trade["exit_date"], bars[65]["date"])
        self.assertEqual(trade["holding_days"], 5)
        bars[65].update(open=80, low=79)
        delayed = run_prototype(bars)["trades"][0]
        self.assertEqual(delayed["reason"], "max_holding_days")
        self.assertEqual(delayed["holding_days"], 6)
        self.assertEqual(delayed["exit_signal_date"], bars[64]["date"])

    def test_causality_future_perturbation_and_truncated_signal_prefix(self):
        bars = fixture((96, 96, 101, 101, 101, 101, 99, 102, 100))
        original = run_prototype(bars)
        altered_bars = copy.deepcopy(bars)
        for bar in altered_bars[64:]:
            bar.update(open=150, high=151, low=149, close=150)
        altered = run_prototype(altered_bars)
        self.assertTrue(original["trades"])
        self.assertEqual(original["trades"][0], altered["trades"][0])
        self.assertEqual(original["equity"][:64], altered["equity"][:64])
        for end in range(60, len(bars)):
            self.assertEqual(run_prototype(bars[:end])["prototype"]["signals"],
                             original["prototype"]["signals"][:end])
        # Current-session final OHLCV cannot affect that session's open fill.
        changed = copy.deepcopy(bars)
        changed[61].update(close=93, high=200, low=90, volume=0)
        current = run_prototype(changed)["trades"][0]
        for key in ("entry_date", "entry_price", "quantity", "entry_commission"):
            self.assertEqual(current[key], original["trades"][0][key])

    def test_evaluation_start_warmup_and_empty_short_inputs(self):
        bars = fixture()
        result = run_prototype(bars, evaluation_start=bars[60]["date"])
        self.assertTrue(result["trades"])
        self.assertTrue(all(point["quantity"] == 0 for point in result["equity"][:61]))
        self.assertFalse(run_prototype(bars, evaluation_start="2099-01-01")["trades"])
        for rows in ([], bars[:10], bars[:60]):
            self.assertEqual(run_prototype(rows)["trades"], [])
        for start in (True, 1, "20180101", "2018-02-30", ""):
            with self.subTest(start=start), self.assertRaises(ValueError):
                run_prototype(bars, evaluation_start=start)

    def test_blocked_entry_cancel_and_exit_retry(self):
        bars = fixture((96, 100, 100, 100, 100, 100))
        bars[61].update(open=110, high=111)
        result = run_prototype(bars)
        self.assertEqual(result["trades"], [])
        self.assertGreater(result["metrics"]["skipped_entries"], 0)
        bars = fixture()
        bars[63].update(open=80, low=79)
        trade = run_prototype(bars)["trades"][0]
        self.assertEqual(trade["exit_signal_date"], bars[62]["date"])
        self.assertEqual(trade["exit_date"], bars[64]["date"])

    def test_terminal_conventions_and_no_last_open_entry(self):
        bars = fixture((96, 96))
        self.assertEqual(run_prototype(bars)["trades"], [])
        bars = fixture((96, 96, 96))
        trade = run_prototype(bars)["trades"][0]
        self.assertEqual(trade["reason"], "end_of_data")
        self.assertTrue(trade["forced_liquidation"])
        self.assertIsNone(trade["exit_signal_date"])
        self.assertEqual(trade["exit_reference_price"], bars[-1]["close"])
        for changes in ({"volume": 0}, {"open": 96, "high": 96, "low": 96, "close": 96}):
            blocked = copy.deepcopy(bars)
            blocked[-1].update(changes)
            result = run_prototype(blocked)
            self.assertEqual(result["trades"], [])
            self.assertGreater(result["metrics"]["open_quantity"], 0)

    def test_malformed_bars_rejected_without_mutation(self):
        bars = fixture()
        cases = [None, {}, [None], list(reversed(bars)), bars + [bars[-1]],
                 [{**bars[0], "symbol": "A"}, {**bars[1], "symbol": "B"}]]
        for key, value in (("open", math.nan), ("close", math.inf), ("volume", -1),
                           ("close", True), ("low", 200), ("date", "20180101")):
            cases.append([{**bars[0], key: value}])
        for rows in cases:
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                run_prototype(rows)


class GenericExitContractTests(unittest.TestCase):
    def test_generic_rejects_malformed_and_mixed_contracts(self):
        bars = fixture()
        entries = [False] * len(bars)
        exits = entries.copy()
        for extra in ({"exit_signals": []}, {"exit_signals": tuple(exits)},
                      {"exit_signals": [0] * len(bars)},
                      {"exit_signals": exits, "exit_policy": "signal_anchored_exit_clock",
                       "original_signal_indices": [None] * len(bars)},
                      {"close_stop_fraction": .03},
                      *({"exit_signals": exits, "close_stop_fraction": value}
                        for value in (True, 0, 1, -1, math.nan, math.inf, ".03"))):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                run_backtest(bars, entry_signals=entries, **extra)
        with self.assertRaises(ValueError):
            run_backtest(bars, exit_signals=exits)

    def test_opt_in_none_is_exactly_default_and_external_entry_only_unchanged(self):
        bars = _synthetic_bars([100] * 20 + [101, 100, 99, 99, 99])
        self.assertEqual(run_backtest(bars), run_backtest(bars, exit_signals=None, close_stop_fraction=None))
        entries = [i == 20 for i in range(len(bars))]
        legacy = run_backtest(bars, entry_signals=entries)
        self.assertEqual(legacy["trades"][0]["reason"], "low_exit")
        generic = run_backtest(bars, entry_signals=entries, exit_signals=[False] * len(bars))
        self.assertEqual(generic["trades"][0]["reason"], "end_of_data")
        self.assertFalse(any("Entry: close above" in text for text in generic["limitations"]))


if __name__ == "__main__":
    unittest.main()
