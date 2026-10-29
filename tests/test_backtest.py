import copy
import hashlib
from decimal import Decimal
from datetime import date, timedelta
import json
import unittest
from pathlib import Path

from marketlab.backtest import DEFAULT_CONFIG, run_backtest
from marketlab.corporate_actions import validate_share_splits


def make_bars(closes, opens=None):
    start = date(2024, 1, 1)
    if opens is None:
        opens = closes[:1] + closes[:-1]
    return [
        {"date": (start + timedelta(days=i)).isoformat(), "open": opens[i],
         "high": max(opens[i], close) + 0.1,
         "low": min(opens[i], close) - 0.1,
         "close": close, "volume": 1000000}
        for i, close in enumerate(closes)
    ]


class BacktestTests(unittest.TestCase):
    def test_default_parameters_and_json_serializable_without_mutation(self):
        bars = make_bars([10] * 20 + [11, 12, 13])
        original = copy.deepcopy(bars)
        config = {"initial_cash": 10000.0}
        result = run_backtest(bars, config)
        json.dumps(result, allow_nan=False)
        self.assertEqual(bars, original)
        self.assertEqual(config, {"initial_cash": 10000.0})
        self.assertEqual(DEFAULT_CONFIG["initial_cash"], 100000.0)
        self.assertEqual(set(result), {"metrics", "trades", "equity", "config", "limitations"})
        self.assertEqual(result["metrics"]["return_basis"], "price_only")
        self.assertEqual(result["metrics"]["price_return"], result["metrics"]["total_return"])
        self.assertEqual(result["metrics"]["benchmark"]["return_basis"], "price_only")
        self.assertEqual(result["config"]["entry_lookback"], 20)

    def test_prior_twenty_closes_and_next_open_not_signal_close(self):
        bars = make_bars([10] * 20 + [11, 12, 13])
        bars[21].update(open=12, high=12.1)
        trade = run_backtest(bars)["trades"][0]
        self.assertEqual(trade["entry_signal_date"], bars[20]["date"])
        self.assertEqual(trade["entry_date"], bars[21]["date"])
        self.assertEqual(trade["entry_reference_price"], 12)
        self.assertGreater(trade["exit_date"], trade["entry_date"])
        self.assertTrue(trade["forced_liquidation"])
        self.assertEqual(trade["reason"], "end_of_data")
        self.assertEqual(trade["quantity"] % 100, 0)
        self.assertGreaterEqual(run_backtest(bars)["equity"][21]["cash"], 5000)

    def test_equal_high_close_is_not_a_breakout_and_short_data_is_cash(self):
        for closes in ([], [10] * 20, [10] * 24):
            result = run_backtest(make_bars(closes))
            self.assertEqual(result["trades"], [])
            self.assertEqual(result["metrics"]["ending_equity"], 100000)

    def test_ten_day_low_exit_is_next_open_and_t_plus_one(self):
        bars = make_bars([10] * 20 + [11, 9, 8, 8])
        trade = run_backtest(bars)["trades"][0]
        self.assertEqual(trade["entry_date"], bars[21]["date"])
        self.assertEqual(trade["exit_signal_date"], bars[21]["date"])
        self.assertEqual(trade["exit_date"], bars[22]["date"])
        self.assertEqual(trade["reason"], "low_exit")
        self.assertFalse(trade["forced_liquidation"])
        self.assertEqual(trade["holding_days"], 2)

    def test_max_holding_twenty_sessions_then_next_open(self):
        bars = make_bars([10] * 20 + [11] * 23)
        trade = run_backtest(bars)["trades"][0]
        self.assertEqual(trade["entry_date"], bars[21]["date"])
        self.assertEqual(trade["exit_signal_date"], bars[39]["date"])
        self.assertEqual(trade["exit_date"], bars[40]["date"])
        self.assertEqual(trade["holding_days"], 20)
        self.assertEqual(trade["reason"], "max_holding_days")

    def test_holding_limit_one_or_two_respects_t_plus_one(self):
        bars = make_bars([10] * 20 + [11] * 5)
        for limit in (1, 2):
            with self.subTest(limit=limit):
                trade = run_backtest(bars, {"max_holding_days": limit})["trades"][0]
                self.assertEqual(trade["entry_date"], bars[21]["date"])
                self.assertEqual(trade["exit_signal_date"], bars[21]["date"])
                self.assertEqual(trade["exit_date"], bars[22]["date"])
                self.assertEqual(trade["holding_days"], 2)
                self.assertEqual(trade["reason"], "max_holding_days")

    def test_commission_slippage_and_benchmark_comparable(self):
        bars = make_bars([10] * 20 + [11, 11, 11])
        result = run_backtest(bars)
        trade = result["trades"][0]
        metric = result["metrics"]
        self.assertGreater(metric["total_commission"], 0)
        self.assertGreater(metric["total_slippage"], 0)
        self.assertAlmostEqual(metric["net_profit"], -metric["total_cost"])
        self.assertAlmostEqual(trade["net_profit"], metric["net_profit"])
        self.assertAlmostEqual(metric["total_return"], metric["benchmark"]["total_return"])
        self.assertEqual(metric["total_cost"], metric["benchmark"]["total_cost"])
        self.assertEqual(metric["benchmark"]["eligible_start_date"], bars[21]["date"])
        self.assertEqual(result["equity"][20]["benchmark_equity"], 100000)
        self.assertGreater(metric["max_drawdown"], 0)
        free = run_backtest(bars, {"commission_rate": 0, "min_commission": 0, "slippage_bps": 0})
        self.assertEqual(free["metrics"]["total_cost"], 0)
        self.assertEqual(free["metrics"]["net_profit"], 0)

    def test_minimum_commission_insufficient_cash_and_no_leverage(self):
        bars = make_bars([10] * 20 + [11, 11, 11])
        result = run_backtest(bars, {"initial_cash": 1200, "reserve_ratio": 0})
        trade = result["trades"][0]
        self.assertEqual(trade["quantity"], 100)
        self.assertEqual(trade["entry_commission"], 5)
        self.assertEqual(trade["exit_commission"], 5)
        self.assertTrue(all(point["cash"] >= 0 for point in result["equity"]))
        poor = run_backtest(bars, {"initial_cash": 100})
        self.assertEqual(poor["trades"], [])
        self.assertGreater(poor["metrics"]["skipped_entries"], 0)

    def test_no_final_session_entry_or_same_day_liquidation(self):
        result = run_backtest(make_bars([10] * 20 + [11, 12]))
        self.assertEqual(result["trades"], [])
        self.assertEqual(result["metrics"]["open_quantity"], 0)
        self.assertEqual(result["metrics"]["benchmark"]["trade_count"], 0)

    def test_limit_proxy_entry_cancels_and_exit_retries(self):
        bars = make_bars([10] * 20 + [11, 9, 8, 8, 8])
        bars[21].update(open=12.1, high=12.2)
        self.assertEqual(run_backtest(bars)["trades"], [])
        bars[21].update(open=11, high=11.1)
        bars[22].update(open=8.1, high=8.2)
        trade = run_backtest(bars)["trades"][0]
        self.assertEqual(trade["exit_date"], bars[23]["date"])
        self.assertEqual(trade["exit_signal_date"], bars[21]["date"])

    def test_limit_proxy_uses_only_open_and_previous_close(self):
        from marketlab.backtest import _can_fill_open
        for price in (9, 8, 11, 12):
            self.assertFalse(_can_fill_open(price, {"close": 10}))
        for price in (9.01, 10, 10.99):
            self.assertTrue(_can_fill_open(price, {"close": 10}))

    def test_same_day_final_prices_range_volume_cannot_change_open_entry(self):
        bars = make_bars([10] * 20 + [11, 11, 11, 11])
        original = run_backtest(bars)["trades"][0]
        changed = copy.deepcopy(bars)
        changed[21].update(high=11, low=11, close=11, volume=0)
        revised = run_backtest(changed)["trades"][0]
        for field in ("entry_date", "entry_price", "entry_reference_price", "quantity", "entry_commission"):
            self.assertEqual(original[field], revised[field])
        changed[21].update(high=20, low=10, close=15, volume=123)
        revised = run_backtest(changed)["trades"][0]
        for field in ("entry_date", "entry_price", "entry_reference_price", "quantity", "entry_commission"):
            self.assertEqual(original[field], revised[field])

    def test_terminal_suspension_keeps_position_and_discloses_it(self):
        bars = make_bars([10] * 20 + [11, 12, 13])
        bars[-1]["volume"] = 0
        result = run_backtest(bars)
        self.assertEqual(result["trades"], [])
        self.assertGreater(result["metrics"]["open_quantity"], 0)
        self.assertTrue(any("remain marked" in item for item in result["limitations"]))

    def test_future_prices_do_not_change_past_equity_or_entry(self):
        bars = make_bars([10] * 20 + [11, 12, 13, 14, 15])
        result = run_backtest(bars)
        changed = copy.deepcopy(bars)
        changed[-1].update(open=20, high=21, low=19, close=20)
        later = run_backtest(changed)
        self.assertEqual(result["equity"][:-1], later["equity"][:-1])
        self.assertEqual(result["trades"][0]["entry_date"], later["trades"][0]["entry_date"])
        self.assertEqual(result["trades"][0]["quantity"], later["trades"][0]["quantity"])

    def test_invalid_config_rejected(self):
        for config in ({"unknown": 1}, {"reserve_ratio": 1}, {"commission_rate": -1},
                       {"min_commission": -1}, {"slippage_bps": 10000}, {"lot_size": 1},
                       {"initial_cash": float("nan")}, {"entry_lookback": 0},
                       {"exit_lookback": 1.5}, {"max_holding_days": True}, []):
            with self.subTest(config=config), self.assertRaises(ValueError):
                run_backtest([], config)

    def test_invalid_bars_rejected(self):
        valid = make_bars([10, 11])
        cases = [None, [{}], [valid[1], valid[0]], [valid[0], valid[0]]]
        for change in ({"date": "20240101"}, {"date": "bad"}, {"volume": -1},
                       {"close": float("inf")}, {"open": 0}, {"high": 1}, {"close": True}):
            bar = valid[0].copy()
            bar.update(change)
            cases.append([bar])
        mixed = copy.deepcopy(valid)
        mixed[0]["symbol"], mixed[1]["symbol"] = "ETF1", "ETF2"
        cases.append(mixed)
        for bars in cases:
            with self.subTest(bars=bars), self.assertRaises(ValueError):
                run_backtest(bars)


def cash_event(bars, registration=21, ex=22, payment=24, **changes):
    event = {"event_id": "synthetic-dividend", "symbol": "TEST", "kind": "cash_distribution",
             "status": "synthetic", "registration_date": bars[registration]["date"],
             "ex_date": bars[ex]["date"], "payment_date": bars[payment]["date"],
             "cash_per_unit_cny": "0.0460"}
    event.update(changes)
    return event


class CashDividendBacktestTests(unittest.TestCase):
    def test_no_actions_preserves_exact_legacy_result(self):
        bars = make_bars([10] * 20 + [11, 12, 13])
        result = run_backtest(bars)
        digest = hashlib.sha256(json.dumps(result, sort_keys=True, allow_nan=False).encode()).hexdigest()
        self.assertEqual(digest, "f48eae077e893b3bf641ab6b736e734d96f8e88790373b66d5feb691e00d8229")
        self.assertEqual(result, run_backtest(bars, actions=[]))

    def test_registration_day_buy_ex_receivable_payment_and_symmetric_accounts(self):
        bars = make_bars([10] * 20 + [11] * 9)
        actions = [cash_event(bars)]
        original = copy.deepcopy((bars, actions))
        result = run_backtest(bars, actions=actions, symbol="TEST")
        self.assertEqual((bars, actions), original)
        json.dumps(result, allow_nan=False)
        metric = result["metrics"]
        benchmark = metric["benchmark"]
        amount = Decimal(actions[0]["cash_per_unit_cny"]) * result["equity"][21]["quantity"]
        self.assertGreater(amount, 0)
        self.assertEqual(metric["events"][0]["registered_units"], result["equity"][21]["quantity"])
        self.assertEqual(Decimal(result["equity"][21]["receivables"]), 0)
        for i in (22, 23, 24):
            self.assertEqual(Decimal(result["equity"][i]["receivables"]), amount)
            self.assertEqual(result["equity"][i]["cash"], result["equity"][21]["cash"])
        self.assertEqual(Decimal(result["equity"][25]["receivables"]), 0)
        self.assertAlmostEqual(result["equity"][25]["cash"], result["equity"][24]["cash"] + float(amount))
        self.assertEqual(metric["events"][0]["available_date"], bars[25]["date"])
        self.assertEqual(metric["events"][0]["status"], "paid")
        self.assertEqual(len(metric["action_ledger"]), 3)
        self.assertEqual(metric["events"], benchmark["events"])
        self.assertEqual(metric["action_ledger"], benchmark["action_ledger"])
        self.assertEqual(metric["total_return"], benchmark["total_return"])
        self.assertEqual(metric["return_basis"], "cash_dividend_included_single_price_source")
        self.assertNotIn("price_return", metric)
        for point in result["equity"]:
            close = next(bar["close"] for bar in bars if bar["date"] == point["date"])
            self.assertAlmostEqual(point["equity"], point["cash"] + point["quantity"] * close + float(Decimal(point["receivables"])))
        self.assertAlmostEqual(metric["net_profit"], -metric["total_cost"] + float(amount))
        trade = result["trades"][0]
        self.assertEqual(trade["price_net_profit"], trade["net_profit"])
        self.assertEqual(Decimal(trade["cash_dividends"]), amount)
        self.assertAlmostEqual(trade["net_profit_including_dividends"], metric["net_profit"])

    def test_registration_day_sale_is_ineligible_benchmark_still_eligible(self):
        bars = make_bars([10] * 20 + [11] * 9)
        result = run_backtest(bars, {"max_holding_days": 2},
                              actions=[cash_event(bars, registration=22, ex=23)], symbol="TEST")
        self.assertEqual(result["trades"][0]["exit_date"], bars[22]["date"])
        self.assertEqual(result["metrics"]["events"][0]["registered_units"], 0)
        self.assertEqual(Decimal(result["metrics"]["cash_dividends"]), 0)
        self.assertGreater(Decimal(result["metrics"]["benchmark"]["cash_dividends"]), 0)

    def test_ex_day_buyer_does_not_receive_previous_registration_right(self):
        bars = make_bars([10] * 20 + [11] * 9)
        result = run_backtest(bars, actions=[cash_event(bars, registration=20, ex=21)], symbol="TEST")
        for metric in (result["metrics"], result["metrics"]["benchmark"]):
            self.assertEqual(metric["events"][0]["registered_units"], 0)
            self.assertEqual(Decimal(metric["cash_dividends"]), 0)

    def test_sale_after_registration_preserves_receivable_and_trade_attribution(self):
        bars = make_bars([10] * 20 + [11] * 9)
        result = run_backtest(bars, {"max_holding_days": 2}, actions=[cash_event(bars)], symbol="TEST")
        self.assertEqual(result["equity"][22]["quantity"], 0)
        amount = Decimal(result["equity"][22]["receivables"])
        self.assertGreater(amount, 0)
        self.assertEqual(Decimal(result["equity"][24]["receivables"]), amount)
        self.assertAlmostEqual(result["equity"][25]["cash"], result["equity"][24]["cash"] + float(amount))
        self.assertEqual(Decimal(result["trades"][0]["cash_dividends"]), amount)
        self.assertEqual(Decimal(result["metrics"]["dividend_cash_paid"]), amount)

    def test_payment_after_window_remains_receivable_not_cash(self):
        bars = make_bars([10] * 20 + [11] * 5)
        event = cash_event(bars, payment_date="2024-03-01")
        result = run_backtest(bars, actions=[event], symbol="TEST")
        metric = result["metrics"]
        self.assertEqual(metric["open_quantity"], 0)
        self.assertGreater(Decimal(metric["receivables"]), 0)
        self.assertEqual(Decimal(metric["dividend_cash_paid"]), 0)
        self.assertEqual(metric["events"][0]["status"], "receivable")
        self.assertAlmostEqual(metric["ending_equity"], result["equity"][-1]["cash"] + float(Decimal(metric["receivables"])))

    def test_ex_after_window_locks_right_but_does_not_recognize_income(self):
        bars = make_bars([10] * 20 + [11] * 5)
        event = cash_event(bars, ex_date="2024-03-01", payment_date="2024-03-05")
        result = run_backtest(bars, actions=[event], symbol="TEST")
        self.assertEqual(result["metrics"]["events"][0]["status"], "registered")
        self.assertGreater(result["metrics"]["events"][0]["registered_units"], 0)
        self.assertEqual(Decimal(result["metrics"]["cash_dividends"]), 0)
        self.assertEqual(Decimal(result["metrics"]["receivables"]), 0)

    def test_terminal_mark_to_close_preserves_record_date_entitlement(self):
        bars = make_bars([10] * 20 + [11, 12, 13])
        event = {"event_id": "terminal-record-date", "symbol": "TEST",
                 "kind": "cash_distribution", "status": "synthetic",
                 "registration_date": bars[-1]["date"], "ex_date": "2024-01-24",
                 "payment_date": "2024-01-26", "cash_per_unit_cny": "0.0460"}
        result = run_backtest(bars, actions=[event], symbol="TEST")
        trade = result["trades"][0]
        self.assertTrue(trade["forced_liquidation"])
        self.assertEqual(trade["exit_date"], bars[-1]["date"])
        for account in (result["metrics"], result["metrics"]["benchmark"]):
            self.assertEqual(account["events"][0]["registered_units"], trade["quantity"])
            self.assertEqual(account["events"][0]["status"], "registered")
            self.assertEqual(Decimal(account["cash_dividends"]), 0)

    def test_cash_release_precedes_next_session_buy_and_is_not_reinvested_early(self):
        bars = make_bars([10] * 20 + [11, 11, 11, 11, 11.5, 11.5, 11.5, 11.5])
        config = {"max_holding_days": 2, "initial_cash": 10000, "reserve_ratio": 0,
                  "commission_rate": 0, "min_commission": 0, "slippage_bps": 0}
        event = cash_event(bars, cash_per_unit_cny="1")
        result = run_backtest(bars, config, actions=[event], symbol="TEST")
        self.assertEqual(result["equity"][24]["cash"], 10000)
        self.assertEqual(result["trades"][1]["entry_date"], bars[25]["date"])
        self.assertEqual(result["trades"][1]["quantity"], 900)
        self.assertEqual(run_backtest(bars, config)["trades"][1]["quantity"], 800)

    def test_payment_on_nonsession_waits_until_next_supplied_session(self):
        bars = make_bars([10] * 20 + [11] * 9)
        event = cash_event(bars, payment_date="2024-01-25")
        bars = bars[:25] + bars[26:]
        result = run_backtest(bars, actions=[event], symbol="TEST")
        self.assertEqual(result["metrics"]["events"][0]["available_date"], "2024-01-27")

    def test_sale_between_registration_and_ex_date_keeps_entitlement(self):
        bars = make_bars([10] * 20 + [11] * 9)
        result = run_backtest(bars, {"max_holding_days": 2},
                              actions=[cash_event(bars, ex=23)], symbol="TEST")
        self.assertEqual(result["equity"][22]["quantity"], 0)
        self.assertEqual(Decimal(result["equity"][22]["receivables"]), 0)
        self.assertGreater(Decimal(result["equity"][23]["receivables"]), 0)
        self.assertGreater(Decimal(result["trades"][0]["cash_dividends"]), 0)

    def test_two_events_are_each_applied_once_and_calls_are_independent(self):
        bars = make_bars([10] * 20 + [11] * 9)
        actions = [cash_event(bars), cash_event(bars, registration=22, ex=23, payment=25,
                                              event_id="second-dividend")]
        result = run_backtest(bars, actions=actions, symbol="TEST")
        self.assertEqual(result, run_backtest(bars, actions=actions, symbol="TEST"))
        self.assertEqual(result, run_backtest(bars, actions=list(reversed(actions)), symbol="TEST"))
        metric = result["metrics"]
        self.assertEqual(len(metric["action_ledger"]), 6)
        self.assertEqual(len({(row["event_id"], row["phase"]) for row in metric["action_ledger"]}), 6)
        self.assertEqual(Decimal(metric["cash_dividends"]),
                         sum(Decimal(event["amount"]) for event in metric["events"]))
        self.assertEqual(Decimal(metric["dividend_cash_paid"]), Decimal(metric["cash_dividends"]))
        self.assertEqual(Decimal(metric["receivables"]), 0)

    def test_invalid_events_fail_closed_before_simulation(self):
        bars = make_bars([10] * 20 + [11] * 9)
        event = cash_event(bars)
        cases = [[event, event], [event, {**event, "event_id": "other"}],
                 {"events": [event], "not_for_backtest_until_complete": True}]
        for changes in ({"kind": "share_split"}, {"kind": "unknown"}, {"symbol": "OTHER"},
                        {"event_id": ""}, {"status": "issuer_notice_archived"}, {"status": {}},
                        {"not_for_backtest_until_complete": True}, {"cash_per_unit_cny": 0.1},
                        {"cash_per_unit_cny": "NaN"}, {"cash_per_unit_cny": "Infinity"},
                        {"cash_per_unit_cny": "-1"}, {"cash_per_unit_cny": "0"},
                        {"cash_per_unit_cny": "1e-3"}, {"cash_per_unit_cny": " 0.1"},
                        {"registration_date": "2023-01-01"}, {"ex_date": event["registration_date"]},
                        {"payment_date": "2024-01-01"}, {"payment_date": "20240125"}):
            cases.append([{**event, **changes}])
        missing = event.copy()
        del missing["event_id"]
        cases.extend([[missing], [None]])
        for actions in cases:
            with self.subTest(actions=actions), self.assertRaises(ValueError):
                run_backtest(bars, actions=actions, symbol="TEST")
        with self.assertRaises(ValueError):
            run_backtest(bars, actions=[event])
        mismatched = [{**bar, "symbol": "OTHER"} for bar in bars]
        with self.assertRaises(ValueError):
            run_backtest(mismatched, actions=[event], symbol="TEST")
        missing_ex = [bar for bar in bars if bar["date"] != event["ex_date"]]
        with self.assertRaises(ValueError):
            run_backtest(missing_ex, actions=[event], symbol="TEST")


def split_event(bars, processing=21, ex=22, ratio="1.5", **changes):
    event = {"event_id": "synthetic-split", "symbol": "TEST", "kind": "share_split",
             "status": "synthetic", "processing_date": bars[processing]["date"],
             "ex_date": bars[ex]["date"], "ratio": ratio,
             "fractional_units": "rounded_up_to_whole_share_per_holder"}
    event.update(changes)
    return event


class ShareSplitBacktestTests(unittest.TestCase):
    def test_unit_only_split_no_longer_masquerades_as_strategy_evaluation(self):
        bars = make_bars([10] * 20 + [11, 12, 8, 8, 8, 8, 8])
        original = copy.deepcopy(bars)
        with self.assertRaisesRegex(ValueError, "signal price scales"):
            run_backtest(bars, splits=[split_event(bars)], symbol="TEST")
        self.assertEqual(bars, original)
        self.assertEqual(run_backtest(bars, splits=[]), run_backtest(bars))

    def test_split_rounding_still_available_without_invalid_performance(self):
        from marketlab.corporate_actions import split_units
        row = split_units(1000, "1.14539")
        self.assertEqual(row["after_units"], 1146)
        self.assertEqual(Decimal(row["rounded_up_units"]), Decimal("0.61"))

    def test_split_dates_must_align_or_fail_closed(self):
        bars = make_bars([10] * 20 + [11] * 9)
        cases = [
            [split_event(bars, ex=23)],
            [split_event(bars, processing=26)],
            [split_event(bars, ratio="1:1.1454")],
            [split_event(bars, ratio="0")],
            [split_event(bars, ratio=1.5)],
            [split_event(bars, fractional_units="rounded_to_nearest")],
            [split_event(bars, status="issuer_notice_archived")],
            [split_event(bars, not_for_backtest_until_complete=True)],
            [split_event(bars, event_id="")],
            [split_event(bars, symbol="OTHER")],
            [split_event(bars), split_event(bars)],
            [split_event(bars, kind="cash_distribution")],
            {"events": [split_event(bars)]},
        ]
        for splits in cases:
            with self.subTest(splits=splits), self.assertRaises(ValueError):
                run_backtest(bars, splits=splits, symbol="TEST")
        self.assertEqual(run_backtest(bars, splits=[], symbol="TEST"), run_backtest(bars))
        with self.assertRaises(ValueError):
            run_backtest(bars, splits=[split_event(bars)])

    def test_issuer_snapshot_split_terms_map_onto_supplied_sessions(self):
        root = Path(__file__).resolve().parents[1]
        snapshot = json.loads((root / "data/actions/issuer_events.json").read_text(encoding="utf-8"))
        issuer = next(event for event in snapshot["events"] if event["kind"] == "share_split")
        # Synthetic calendar fixture; validating notice dates needs no unlicensed Tencent rows.
        bars = [{"date": day, "symbol": "sh510500", "open": 10, "high": 11,
                 "low": 9, "close": 10, "volume": 1000} for day in
                ("2022-08-24", "2022-08-25", "2022-08-26", "2022-08-29", "2022-08-30", "2022-08-31")]
        self.assertEqual([bar["date"] for bar in bars],
                         ["2022-08-24", "2022-08-25", "2022-08-26", "2022-08-29", "2022-08-30",
                          "2022-08-31"])
        event = {"event_id": "sh510500-split-2022", "symbol": "sh510500", "kind": "share_split",
                 "status": "validated_share_split", "processing_date": issuer["processing_date"],
                 "ex_date": issuer["effective_next_session"], "ratio": issuer["ratio"],
                 "fractional_units": issuer["fractional_units"]}
        self.assertEqual(validate_share_splits([event], "sh510500", bars)[0]["ratio"], "1.14539")
        self.assertNotEqual(issuer["ratio"], "1.1454")
        with self.assertRaises(ValueError):
            validate_share_splits([{**event, "ex_date": "2022-08-30"}], "sh510500", bars)

    def test_external_close_signals_fill_next_open_without_breakout_and_keep_default_identical(self):
        bars = make_bars([10] * 26)
        signals = [False] * len(bars)
        signals[20] = True
        original = copy.deepcopy(signals)
        self.assertEqual(run_backtest(bars), run_backtest(bars, entry_signals=None))
        self.assertEqual(run_backtest(bars)["trades"], [])
        trade = run_backtest(bars, entry_signals=signals)["trades"][0]
        self.assertEqual(trade["entry_signal_date"], bars[20]["date"])
        self.assertEqual(trade["entry_date"], bars[21]["date"])
        self.assertEqual(trade["entry_reason"], "mechanism_signal")
        self.assertEqual(signals, original)
        self.assertEqual(run_backtest(bars, entry_signals=[False] * len(bars))["trades"], [])

    def test_external_signal_prefix_and_evaluation_boundary(self):
        bars = make_bars([10] * 28)
        signals = [False] * len(bars)
        signals[20] = True
        early = run_backtest(bars[:25], entry_signals=signals[:25])
        longer = run_backtest(bars, entry_signals=signals)
        self.assertEqual(early["equity"][:-1], longer["equity"][:24])
        self.assertEqual(early["trades"][0]["entry_date"], longer["trades"][0]["entry_date"])
        gated = run_backtest(bars, entry_signals=signals, evaluation_start=bars[21]["date"])
        self.assertEqual(gated["trades"], [])
        signals[21] = True
        gated = run_backtest(bars, entry_signals=signals, evaluation_start=bars[21]["date"])
        self.assertEqual(gated["trades"][0]["entry_date"], bars[22]["date"])

    def test_external_signal_alignment_and_bool_only(self):
        bars = make_bars([10] * 24)
        for invalid in ([], [False] * 23, [False] * 23 + [1],
                        tuple([False] * 24), [False] * 23 + [None]):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                run_backtest(bars, entry_signals=invalid)

    def test_v4_entry_filter_and_evaluation_start_keep_warmup_bars(self):
        closes = [100] * 50 + [10] * 49 + [11, 12, 12, 12]
        bars = make_bars(closes)
        bars[100].update(open=10.5, high=12.1, low=10.4)
        plain = run_backtest(bars, {"entry_lookback": 20})
        gated = run_backtest(bars, {"entry_lookback": 20},
                             entry_filters={"trend_lookback": 50},
                             evaluation_start=bars[99]["date"])
        self.assertEqual(len(plain["trades"]), 1)
        self.assertEqual(gated["trades"], [])
        self.assertEqual(gated["evaluation_start"], bars[99]["date"])
        self.assertEqual(gated["equity"][98]["equity"], DEFAULT_CONFIG["initial_cash"])

    def test_v4_volatility_gate_blocks_entries_and_rejects_invalid_contract(self):
        bars = make_bars([10] * 20 + [11, 12, 13, 14])
        gated = run_backtest(bars, entry_filters={"volatility_lookback": 2,
                                                  "max_annualized_volatility": 0.0001})
        self.assertEqual(gated["trades"], [])
        for filters in ({"volatility_lookback": 20},
                        {"volatility_lookback": 1, "max_annualized_volatility": 0.2},
                        {"trend_lookback": True},
                        {"unexpected": 1}):
            with self.subTest(filters=filters), self.assertRaises(ValueError):
                run_backtest(bars, entry_filters=filters)


if __name__ == "__main__":
    unittest.main()
