"""Synthetic tests for the VS-1 volatility-state rule and its run guards; never market evidence."""
import hashlib
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from statistics import pstdev

from marketlab import vol_state_backtest as vs


def bars_from(closes, start=date(2018, 1, 1), opens=None):
    opens = opens or closes[:1] + closes[:-1]
    return [{"date": (start + timedelta(days=i)).isoformat(), "open": o, "high": max(o, c) + 0.5,
             "low": min(o, c) - 0.5, "close": c, "volume": 1000}
            for i, (o, c) in enumerate(zip(opens, closes))]


def spike_path():
    """365 calm 2018 sessions, calm 2019 start, a +20%/-16.7% shock, then calm again."""
    closes = [100.0] * 365 + [100.0] * 10 + [120.0, 100.0] + [100.0] * 48
    return bars_from(closes)


class StateTests(unittest.TestCase):
    def test_boundary_is_at_or_above_one_percent(self):
        self.assertEqual(vs.HIGH_BOUNDARY, 0.01)
        self.assertTrue(vs.is_high(0.01))
        self.assertTrue(vs.is_high(0.0100001))
        self.assertFalse(vs.is_high(0.0099999))

    def test_undefined_until_twenty_returns_exist(self):
        bars = bars_from([100 + (i % 3) for i in range(30)])
        state = vs.volatility_states(bars)
        self.assertTrue(all(s is None for s in state[:20]))
        self.assertTrue(all(s is not None for s in state[20:]))
        entry, exit_ = vs.signals(bars)
        self.assertFalse(any(entry[:20]) or any(exit_[:20]))

    def test_state_is_population_sd_of_twenty_returns_ending_today(self):
        closes = [100 + (i * 7 % 5) for i in range(40)]
        bars = bars_from(closes)
        state = vs.volatility_states(bars)
        i = 33
        returns = [closes[k] / closes[k - 1] - 1 for k in range(i - 19, i + 1)]
        self.assertAlmostEqual(state[i]["volatility"], pstdev(returns), places=15)
        self.assertEqual(state[i]["high"], pstdev(returns) >= 0.01)

    def test_no_lookahead_future_bars_cannot_change_earlier_state(self):
        base = bars_from([100 + (i * 7 % 5) for i in range(80)])
        altered = [dict(b) for b in base]
        for b in altered[50:]:
            b["close"] *= 1.5
            b["open"] *= 1.5
            b["high"] *= 1.5
            b["low"] *= 1.5
        self.assertEqual(vs.volatility_states(base)[:50], vs.volatility_states(altered)[:50])
        self.assertTrue(vs.causality_check(base))

    def test_causality_check_rejects_a_lookahead_signal(self):
        bars = bars_from([100 + (i * 7 % 5) for i in range(80)])

        def peeking(prefix):
            entry, exit_ = vs.signals(prefix)
            if len(prefix) < 80:
                return [False] * len(prefix), exit_
            return [True] * len(prefix), exit_  # full-sample knowledge changes earlier flags

        with self.assertRaises(ValueError):
            vs.causality_check(bars, signal_fn=peeking)

    def test_entry_is_low_exit_is_high_without_hysteresis(self):
        bars = spike_path()
        state = vs.volatility_states(bars)
        entry, exit_ = vs.signals(bars)
        for s, e, x in zip(state, entry, exit_):
            if s is None:
                self.assertEqual((e, x), (False, False))
            else:
                self.assertEqual((e, x), (not s["high"], s["high"]))
        self.assertTrue(any(exit_) and any(entry))


class EngineIntegrationTests(unittest.TestCase):
    def test_trades_execute_next_open_and_warmup_never_trades(self):
        bars = spike_path()
        run = vs.run_cell(bars, vs.SCENARIOS[0], "2019-01-01")
        trades = run["trades"]
        self.assertGreaterEqual(len(trades), 2)
        self.assertTrue(all(t["entry_date"] >= "2019-01-01" for t in trades))
        first = trades[0]
        self.assertEqual(first["entry_signal_date"], bars[365]["date"])
        self.assertEqual(first["entry_date"], bars[366]["date"])
        self.assertEqual(first["exit_signal_date"], bars[375]["date"])
        self.assertEqual(first["exit_date"], bars[376]["date"])
        self.assertEqual(first["reason"], "exit_signal")
        self.assertEqual(trades[1]["entry_signal_date"], bars[396]["date"])
        self.assertEqual(trades[1]["entry_date"], bars[397]["date"])
        self.assertTrue(trades[-1]["forced_liquidation"])

    def test_entry_delay_scenario_shifts_entries_only(self):
        bars = spike_path()
        run = vs.run_cell(bars, vs.SCENARIOS[2], "2019-01-01")
        self.assertEqual(run["trades"][0]["entry_date"], bars[367]["date"])
        self.assertEqual(run["trades"][0]["exit_date"], bars[376]["date"])

    def test_engine_runs_pass_accounting_and_trade_reconciliation_prechecks(self):
        bars = spike_path()
        for run in (vs.run_cell(bars, vs.SCENARIOS[0], "2019-01-01"), vs.run_buy_hold(bars, "2019-01-01"),
                    vs.run_channel(bars, "2019-01-01")):
            self.assertEqual(vs.precheck_run(run, "TEST", "2019"), [])

    def test_buy_hold_and_channel_controls_run_the_same_fold(self):
        bars = spike_path()
        hold = vs.run_buy_hold(bars, "2019-01-01")
        self.assertEqual(len(hold["trades"]), 1)
        self.assertEqual(hold["trades"][0]["entry_date"], bars[366]["date"])
        self.assertTrue(hold["trades"][0]["forced_liquidation"])
        channel = vs.run_channel(bars, "2019-01-01")
        self.assertIn("metrics", channel)


class RefusalTests(unittest.TestCase):
    def test_protocol_hash_binds_the_committed_hypothesis_document(self):
        self.assertEqual(vs.verify_protocol(), vs.PROTOCOL_SHA256)
        with tempfile.TemporaryDirectory() as tmp:
            changed = Path(tmp) / "hyp.md"
            changed.write_bytes(vs.DOC_PATH.read_bytes() + b"\nedit")
            with self.assertRaisesRegex(ValueError, "protocol hash"):
                vs.verify_protocol(changed)

    def test_window_guard_rejects_data_outside_2018_2021(self):
        early = bars_from([100.0] * 30, start=date(2017, 12, 1))
        late = bars_from([100.0] * 30, start=date(2021, 12, 20))
        for bars in (early, late):
            with self.assertRaisesRegex(ValueError, "window"):
                vs.check_window(bars)
        vs.check_window(bars_from([100.0] * 30, start=date(2018, 3, 1)))

    def test_only_the_three_development_folds_are_runnable(self):
        bars = spike_path()
        for bad in ("2018-01-01", "2022-01-01", "2019-06-01"):
            with self.assertRaisesRegex(ValueError, "fold"):
                vs.run_cell(bars, vs.SCENARIOS[0], bad)

    def test_budget_is_exactly_eighteen_cells_plus_twelve_controls(self):
        self.assertEqual((vs.MAX_CANDIDATE_CELLS, vs.MAX_CONTROL_CALLS, vs.MAX_BACKTESTS), (18, 12, 30))
        calls = []

        def runner(effect_key, action):
            calls.append(effect_key)
            return {"effect_key": effect_key}

        plan = vs.cell_plan()
        self.assertEqual(len(plan), 30)
        self.assertEqual(sum(p["kind"] == "candidate" for p in plan), 18)
        self.assertEqual(sum(p["kind"] != "candidate" for p in plan), 12)
        vs.execute_plan(plan, runner, lambda p: {})
        self.assertEqual(len(calls), 30)
        with self.assertRaisesRegex(ValueError, "budget"):
            vs.execute_plan(plan + [plan[0]], runner, lambda p: {})
        self.assertEqual(len(calls), 30)  # refused before any further engine call
        with self.assertRaisesRegex(ValueError, "budget"):
            vs.execute_plan(plan[:-1], runner, lambda p: {})


def cell(scenario, symbol, fold, ret, dd, trips=3, cost=500.0):
    return {"scenario": scenario, "symbol": symbol, "fold": fold,
            "metrics": {"price_return": ret, "max_drawdown": dd, "round_trips": trips, "total_cost": cost}}


def good_inputs():
    symbols, folds = ("sh.510300", "sh.510500"), ("2019", "2020", "2021")
    cells = [cell(s, y_, f, 0.10, 0.05) for s in ("primary", "cost_stress", "entry_delay_stress")
             for y_ in symbols for f in folds]
    bh = [cell("primary", y_, f, 0.12, 0.20, 1) for y_ in symbols for f in folds]
    channel = [cell("primary", y_, f, 0.02, 0.10, 3) for y_ in symbols for f in folds]
    mech = {f"{y_}|{f}": {"high_count": 40, "low_count": 150, "high_mean": 0.012, "low_mean": 0.008}
            for y_ in symbols for f in folds}
    return cells, {"buy_hold": bh, "channel": channel}, mech


class GateTests(unittest.TestCase):
    def evaluate(self, cells=None, controls=None, mech=None, prechecks=()):
        c, k, m = good_inputs()
        return vs.evaluate(cells if cells is not None else c, controls or k, mech if mech is not None else m, list(prechecks))

    def test_all_gates_pass_is_development_support_and_never_more(self):
        result = self.evaluate()
        self.assertEqual(result["status"], "DEVELOPMENT_SUPPORT")
        self.assertFalse(result["winner_claim_permitted"])
        self.assertFalse(result["independent_validation"])
        self.assertTrue(all(g["passed"] for g in result["gates"].values()), result["gates"])

    def test_risk_failure_rejects_and_takes_precedence(self):
        cells, controls, mech = good_inputs()
        cells[0]["metrics"]["max_drawdown"] = 0.11
        cells[1]["metrics"]["round_trips"] = 0  # sample failure too
        result = self.evaluate(cells)
        self.assertEqual(result["status"], "REJECTED")
        self.assertFalse(result["gates"]["A1"]["passed"])
        self.assertFalse(result["gates"]["B"]["passed"])

    def test_relative_drawdown_and_fold_breadth_gates(self):
        cells, controls, mech = good_inputs()
        for c in cells:
            if c["scenario"] == "primary" and c["symbol"] == "sh.510300":
                c["metrics"]["max_drawdown"] = 0.16  # > 0.75 x 0.20 but A1 also fails
        self.assertFalse(self.evaluate(cells)["gates"]["A2"]["passed"])
        cells, controls, mech = good_inputs()
        for c in controls["buy_hold"]:
            c["metrics"]["max_drawdown"] = 0.04  # candidate (0.05) worse in every fold
        result = self.evaluate(cells, controls)
        self.assertFalse(result["gates"]["A3"]["passed"])
        self.assertEqual(result["status"], "REJECTED")

    def test_sample_failure_is_inconclusive_before_profit_rejection(self):
        cells, controls, mech = good_inputs()
        cells[3]["metrics"]["round_trips"] = 0
        for c in cells:
            if c["scenario"] == "cost_stress":
                c["metrics"]["price_return"] = -0.01
        result = self.evaluate(cells)
        self.assertEqual(result["status"], "INCONCLUSIVE")
        self.assertFalse(result["gates"]["C1"]["passed"])

    def test_one_round_trip_per_cell_is_the_sample_floor_and_whipsaw_is_flagged_not_gated(self):
        cells, controls, mech = good_inputs()
        for c in cells:
            c["metrics"]["round_trips"] = 1
        self.assertTrue(self.evaluate(cells)["gates"]["B"]["passed"])
        cells[0]["metrics"]["round_trips"] = 25
        result = self.evaluate(cells)
        self.assertTrue(result["gates"]["B"]["passed"])
        self.assertEqual(result["scenarios"]["primary"]["cost_whipsaw_cells"], ["sh.510300:2019"])

    def test_return_and_cost_gates_reject(self):
        for field, value, gate in (("price_return", -0.01, "C1"), ("total_cost", 2000.01, "C2")):
            cells, controls, mech = good_inputs()
            for c in cells:
                if c["scenario"] == "primary":
                    c["metrics"][field] = value
            if gate == "C1":
                for c in cells:
                    c["metrics"][field] = value
            result = self.evaluate(cells)
            self.assertEqual(result["status"], "REJECTED", gate)
            self.assertFalse(result["gates"][gate]["passed"])
        cells, controls, mech = good_inputs()
        for c in controls["buy_hold"]:
            c["metrics"]["price_return"] = 0.40  # candidate 0.10 gives up 0.30 > 0.15
        self.assertFalse(self.evaluate(cells, controls)["gates"]["C3"]["passed"])

    def test_benchmark_failure_is_a_valid_negative_outcome(self):
        cells, controls, mech = good_inputs()
        for c in controls["channel"]:
            c["metrics"]["price_return"] = 0.10
            c["metrics"]["max_drawdown"] = 0.04  # channel ratio 2.5 beats candidate 2.0
        result = self.evaluate(cells, controls)
        self.assertEqual(result["status"], "NOT_BETTER_THAN_BENCHMARK")
        self.assertFalse(result["gates"]["D"]["passed"])

    def test_zero_drawdown_denominator_counts_as_failure(self):
        cells, controls, mech = good_inputs()
        for c in controls["buy_hold"]:
            c["metrics"]["max_drawdown"] = 0.0
        self.assertFalse(self.evaluate(cells, controls)["gates"]["D"]["passed"])

    def test_mechanism_stability_gate_caps_at_inconclusive(self):
        cells, controls, mech = good_inputs()
        keys = list(mech)
        for key in keys[:2]:
            mech[key]["high_mean"] = mech[key]["low_mean"]  # difference <= 0 in two defined cells
        result = self.evaluate(cells, controls, mech)
        self.assertFalse(result["gates"]["E"]["passed"])
        self.assertEqual(result["status"], "INCONCLUSIVE")
        cells, controls, mech = good_inputs()
        for key in list(mech)[:3]:
            mech[key]["high_count"] = 9  # undefined: fewer than 4 of 6 defined
        self.assertFalse(self.evaluate(cells, controls, mech)["gates"]["E"]["passed"])

    def test_one_unstable_mechanism_cell_is_tolerated(self):
        cells, controls, mech = good_inputs()
        key = next(iter(mech))
        mech[key]["high_mean"] = mech[key]["low_mean"] - 0.001
        self.assertTrue(self.evaluate(cells, controls, mech)["gates"]["E"]["passed"])

    def test_precheck_failure_is_invalid_not_a_market_result(self):
        result = self.evaluate(prechecks=["P1 equity identity failed"])
        self.assertEqual(result["status"], "INVALID")
        self.assertIn("P1 equity identity failed", result["reasons"])

    def test_range_by_state_groups_next_session_range_by_prior_close_state(self):
        bars = spike_path()
        stats = vs.range_by_state(bars, "2019")
        self.assertEqual(stats["high_count"] + stats["low_count"],
                         sum(1 for b in bars if b["date"].startswith("2019")))
        self.assertGreater(stats["high_count"], 0)
        self.assertGreater(stats["high_mean"], stats["low_mean"])


if __name__ == "__main__":
    unittest.main()
