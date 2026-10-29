"""Synthetic split-only price-series tests; no market data, never evidence of real performance."""
import copy
import unittest
from datetime import date, timedelta
from decimal import Decimal, localcontext

from marketlab.backtest import run_backtest
from marketlab.corporate_actions import (scale_cash_actions_to_split_scale, split_adjust_bars,
                                         validate_share_splits, verify_split_adjusted_bars)

CFG = {"initial_cash": 10000, "reserve_ratio": 0, "commission_rate": 0, "min_commission": 0,
       "slippage_bps": 0}


def bars_from(closes, volume=1000, opens=None):
    start = date(2024, 1, 1)
    opens = opens or closes[:1] + closes[:-1]
    return [{"date": (start + timedelta(days=i)).isoformat(), "open": o, "high": max(o, c) + 0.1,
             "low": min(o, c) - 0.1, "close": c, "volume": volume} for i, (o, c) in enumerate(zip(opens, closes))]


def split(bars, processing, ratio, event_id=None, **changes):
    event = {"event_id": event_id or f"split-{processing}", "symbol": "TEST", "kind": "share_split",
             "status": "synthetic", "processing_date": bars[processing]["date"],
             "ex_date": bars[processing + 1]["date"], "ratio": ratio,
             "fractional_units": "rounded_up_to_whole_share_per_holder"}
    event.update(changes)
    return event


def dividend(bars, registration, ex, payment, amount, **changes):
    event = {"event_id": "div-1", "symbol": "TEST", "kind": "cash_distribution", "status": "synthetic",
             "registration_date": bars[registration]["date"], "ex_date": bars[ex]["date"],
             "payment_date": bars[payment]["date"], "cash_per_unit_cny": amount}
    event.update(changes)
    return event


class SplitAdjustBarsTests(unittest.TestCase):
    def test_one_split_scales_earlier_prices_down_and_volume_up(self):
        bars = bars_from([10.0] * 10 + [5.5] * 6)
        original = copy.deepcopy(bars)
        adjusted = split_adjust_bars(bars, [split(bars, 9, "2")], "TEST")
        self.assertEqual(bars, original)
        for before, after in zip(bars[:10], adjusted[:10]):
            for key in ("open", "high", "low", "close"):
                self.assertEqual(Decimal(repr(after[key])), Decimal(repr(before[key])) / 2)
            self.assertEqual(after["volume"], before["volume"] * 2)
            self.assertEqual((after["adjustment"], after["split_adjustment_factor"]), ("split_only", "2"))
            self.assertEqual(after["raw_close"], before["close"])
        for before, after in zip(bars[10:], adjusted[10:]):
            self.assertEqual({k: after[k] for k in before}, before)
            self.assertEqual((after["adjustment"], after["split_adjustment_factor"]), ("split_only", "1"))
        self.assertEqual(adjusted, split_adjust_bars(bars, [split(bars, 9, "2")], "TEST"))

    def test_two_splits_use_the_cumulative_later_ratio(self):
        bars = bars_from([12.0] * 16)
        events = [split(bars, 4, "2"), split(bars, 9, "1.5")]
        adjusted = split_adjust_bars(bars, events, "TEST")
        self.assertEqual([row["split_adjustment_factor"] for row in adjusted[:5]], ["3.0"] * 5)
        self.assertEqual([row["split_adjustment_factor"] for row in adjusted[5:10]], ["1.5"] * 5)
        self.assertEqual({row["split_adjustment_factor"] for row in adjusted[10:]}, {"1"})
        self.assertEqual(adjusted[0]["close"], 4.0)
        self.assertEqual(adjusted[7]["close"], 8.0)
        self.assertEqual(adjusted[12]["close"], 12.0)
        self.assertEqual(adjusted[0]["volume"], 3000)
        verify_split_adjusted_bars(adjusted, events, "TEST")

    def test_no_split_is_identity_with_marker(self):
        bars = bars_from([10.0] * 5)
        for events in ([], None):
            adjusted = split_adjust_bars(bars, events, "TEST")
            self.assertEqual([{k: v for k, v in row.items()
                               if k not in ("adjustment", "split_adjustment_factor", "raw_close")}
                              for row in adjusted], bars)
            self.assertEqual({row["split_adjustment_factor"] for row in adjusted}, {"1"})
        verify_split_adjusted_bars(adjusted, [], "TEST")

    def test_unsupported_or_inconsistent_inputs_are_rejected(self):
        bars = bars_from([10.0] * 16)
        a, b = split(bars, 4, "2"), split(bars, 9, "1.5")
        bad = [
            [b, a], [a, a], [a, {**b, "event_id": a["event_id"]}],
            [{**a, "kind": "share_conversion"}], [{**a, "ratio": "0"}], [{**a, "ratio": "-2"}],
            [{**a, "ratio": 2}], [{**a, "ex_date": bars[6]["date"]}],
            [{**a, "ex_date": "2030-01-01", "processing_date": "2029-12-31"}],
            [{**a, "status": "issuer_notice_archived"}],
        ]
        for events in bad:
            with self.subTest(events=events), self.assertRaises(ValueError):
                split_adjust_bars(bars, events, "TEST")
        with self.assertRaises(ValueError):
            split_adjust_bars(bars, [a], None)
        with self.assertRaises(ValueError):
            split_adjust_bars(bars[::-1], [a], "TEST")

    def test_double_or_dividend_adjustment_is_rejected(self):
        bars = bars_from([10.0] * 10)
        events = [split(bars, 4, "2")]
        once = split_adjust_bars(bars, events, "TEST")
        with self.assertRaisesRegex(ValueError, "already adjusted"):
            split_adjust_bars(once, events, "TEST")
        for marker in ({"adjustment": "qfq"}, {"adjustment": "hfq"}, {"adjustflag": "2"}):
            with self.subTest(marker=marker), self.assertRaisesRegex(ValueError, "already adjusted"):
                split_adjust_bars([{**row, **marker} for row in bars], events, "TEST")

    def test_verify_rejects_unadjusted_mismatched_and_tampered_series(self):
        bars = bars_from([10.0] * 10)
        events = [split(bars, 4, "2")]
        once = split_adjust_bars(bars, events, "TEST")
        verify_split_adjusted_bars(once, events, "TEST")
        with self.assertRaisesRegex(ValueError, "split_only"):
            verify_split_adjusted_bars(bars, events, "TEST")
        with self.assertRaisesRegex(ValueError, "factor"):
            verify_split_adjusted_bars(once, [split(bars, 4, "3")], "TEST")
        with self.assertRaisesRegex(ValueError, "factor"):
            verify_split_adjusted_bars(once, [], "TEST")
        tampered = copy.deepcopy(once)
        tampered[0]["close"] = 9.0
        with self.assertRaisesRegex(ValueError, "raw_close"):
            verify_split_adjusted_bars(tampered, events, "TEST")

    def test_cash_per_unit_is_scaled_by_later_splits_only(self):
        bars = bars_from([10.0] * 16)
        events = [split(bars, 9, "1.5")]
        early = dividend(bars, 3, 4, 6, "0.6")
        late = dividend(bars, 11, 12, 13, "0.6", event_id="div-2")
        scaled = scale_cash_actions_to_split_scale([early, late], events)
        self.assertEqual(Decimal(scaled[0]["cash_per_unit_cny"]), Decimal("0.4"))
        self.assertEqual(scaled[0]["raw_cash_per_unit_cny"], "0.6")
        self.assertEqual(scaled[0]["split_scale_factor"], "1.5")
        self.assertEqual(scaled[1]["cash_per_unit_cny"], "0.6")
        self.assertEqual(scaled[1]["split_scale_factor"], "1")
        self.assertEqual(early["cash_per_unit_cny"], "0.6")
        self.assertEqual(scale_cash_actions_to_split_scale([early], []), [early])
        # Registration at the processing-date close is ambiguous about which side holds the new units.
        with self.assertRaises(ValueError):
            scale_cash_actions_to_split_scale([dividend(bars, 9, 10, 12, "0.6")], events)


class SplitBacktestTests(unittest.TestCase):
    def economic_bars(self):
        # Raw closes halve at the split session with no economic move: 10 -> 5.2 raw is a +4% real gain.
        closes = [10.0] * 22 + [5.2] * 3 + [6.0] * 3
        return bars_from(closes)

    def adjusted_run(self, **kwargs):
        raw = self.economic_bars()
        events = [split(raw, 21, "2")]
        adjusted = split_adjust_bars(raw, events, "TEST")
        result = run_backtest(adjusted, CFG, splits=events, symbol="TEST", price_basis="split_only", **kwargs)
        return raw, events, adjusted, result

    def test_buy_and_hold_across_split_equals_the_economic_return(self):
        raw, events, adjusted, result = self.adjusted_run()
        bench = result["metrics"]["benchmark"]
        trade = bench["trades"][0]
        units_adjusted = trade["quantity"]
        self.assertEqual((trade["entry_date"], trade["exit_date"]), (raw[21]["date"], raw[-1]["date"]))
        old_units = Decimal(units_adjusted) / 2
        economic_profit = old_units * (2 * Decimal("6.0") - Decimal("10.0"))
        self.assertAlmostEqual(bench["net_profit"], float(economic_profit), places=6)
        self.assertAlmostEqual(trade["exit_price"] / trade["entry_price"] - 1,
                               float(2 * Decimal("6.0") / Decimal("10.0") - 1), places=12)
        # A flat economic price does not jump at the split session on the adjusted scale.
        equity = {row["date"]: row["benchmark_equity"] for row in result["equity"]}
        self.assertAlmostEqual(equity[raw[21]["date"]], equity[raw[22]["date"]] / (5.2 / 5.0), places=6)

    def test_metadata_states_the_basis_and_what_is_not_claimed(self):
        raw, events, adjusted, result = self.adjusted_run()
        metrics = result["metrics"]
        self.assertIs(metrics["split_adjustment_applied"], True)
        self.assertEqual(metrics["price_basis"], "split_only")
        self.assertEqual(metrics["return_basis"], "price_only")
        self.assertIs(metrics["not_total_return"], True)
        info = result["split_adjustment"]
        self.assertEqual(info["basis"], "split_only")
        self.assertIs(info["dividend_adjusted"], False)
        self.assertIs(info["split_session_execution_verified"], False)
        self.assertEqual(info["unit_convention"], "account_on_split_adjusted_scale_no_unit_conversion")
        self.assertIs(metrics["dividend_adjusted_prices"], False)
        self.assertEqual(result["splits"], events)
        for ledger in (metrics["splits"][0], metrics["benchmark"]["splits"][0]):
            self.assertEqual(ledger["before_units"], ledger["after_units"])
            self.assertEqual(ledger["unit_conversion"], "none_account_on_split_adjusted_scale")
        self.assertEqual(metrics["benchmark"]["splits"][0]["before_units"], metrics["benchmark"]["trades"][0]["quantity"])
        text = " ".join(result["limitations"])
        for phrase in ("NOT total-return", "reference price", "odd-lot"):
            self.assertIn(phrase, text)

    def test_unadjusted_bars_with_a_split_event_are_still_refused(self):
        raw = self.economic_bars()
        original = copy.deepcopy(raw)
        with self.assertRaisesRegex(ValueError, "signal price scales"):
            run_backtest(raw, CFG, splits=[split(raw, 21, "2")], symbol="TEST")
        with self.assertRaises(ValueError):  # claiming split_only without marked bars
            run_backtest(raw, CFG, splits=[split(raw, 21, "2")], symbol="TEST", price_basis="split_only")
        self.assertEqual(raw, original)

    def test_inconsistent_split_only_inputs_are_refused(self):
        raw = self.economic_bars()
        events = [split(raw, 21, "2")]
        adjusted = split_adjust_bars(raw, events, "TEST")
        cases = {
            "mismatched ratio": dict(splits=[split(raw, 21, "3")], symbol="TEST", price_basis="split_only"),
            "dropped events": dict(splits=[], symbol="TEST", price_basis="split_only"),
            "no events": dict(price_basis="split_only"),
            "missing basis": dict(splits=events, symbol="TEST"),
            "conversion": dict(splits=[{**events[0], "kind": "share_conversion"}], symbol="TEST",
                               price_basis="split_only"),
        }
        for name, kwargs in cases.items():
            with self.subTest(name), self.assertRaises(ValueError):
                run_backtest(adjusted, CFG, **kwargs)
        twice = copy.deepcopy(adjusted)
        for row in twice:  # a second adjustment pass relabelled to look consistent
            row["open"], row["high"], row["low"], row["close"] = (
                row[k] / 2 if row["split_adjustment_factor"] != "1" else row[k]
                for k in ("open", "high", "low", "close"))
        with self.assertRaisesRegex(ValueError, "raw_close"):
            run_backtest(twice, CFG, splits=events, symbol="TEST", price_basis="split_only")
        for marker in ("qfq", "hfq"):
            with self.subTest(marker), self.assertRaises(ValueError):
                run_backtest([{**row, "adjustment": marker} for row in adjusted], CFG,
                             splits=events, symbol="TEST", price_basis=marker)
            with self.subTest(marker + " label on split bars"), self.assertRaises(ValueError):
                run_backtest(adjusted, CFG, splits=events, symbol="TEST", price_basis=marker)
        with self.assertRaises(ValueError):
            run_backtest(adjusted, CFG, target_weights=[0.0] * len(adjusted))

    def test_split_only_without_events_equals_raw_run_on_the_same_prices(self):
        raw = bars_from([10.0] * 21 + [11.0, 12.0, 13.0])
        adjusted = split_adjust_bars(raw, [], "TEST")
        result = run_backtest(adjusted, CFG, splits=[], symbol="TEST", price_basis="split_only")
        plain = run_backtest(raw, CFG)
        self.assertEqual(result["metrics"]["ending_equity"], plain["metrics"]["ending_equity"])
        self.assertEqual(len(result["trades"]), len(plain["trades"]))
        self.assertIs(result["metrics"]["split_adjustment_applied"], True)

    def test_dividend_before_a_split_is_paid_in_adjusted_units_consistently(self):
        closes = [10.0] * 22 + [9.0, 9.0, 9.0] + [4.6] * 5
        raw = bars_from(closes)
        events = [split(raw, 24, "2")]
        action = dividend(raw, 22, 23, 26, "0.5")
        adjusted = split_adjust_bars(raw, events, "TEST")
        result = run_backtest(adjusted, CFG, actions=[action], splits=events, symbol="TEST",
                              price_basis="split_only")
        bench = result["metrics"]["benchmark"]
        old_units = Decimal(bench["events"][0]["registered_units"]) / 2
        self.assertAlmostEqual(float(bench["events"][0]["amount"]), float(old_units * Decimal("0.5")), places=9)
        self.assertEqual(bench["events"][0]["status"], "paid")
        self.assertAlmostEqual(float(bench["dividend_cash_paid"]), float(old_units * Decimal("0.5")), places=9)
        self.assertEqual(result["corporate_actions"]["events"][0]["raw_cash_per_unit_cny"], "0.5")
        self.assertEqual(result["corporate_actions"]["events"][0]["split_scale_factor"], "2")
        self.assertIs(result["metrics"]["dividend_adjusted_prices"], False)
        self.assertNotIn("No splits are supported", " ".join(result["limitations"]))
        # Raw-scale actions after the split need no scaling and the same input stays unmodified.
        self.assertEqual(action["cash_per_unit_cny"], "0.5")


REAL_RATIO = "0.28032483"
HYPOTHETICAL_RATIO = "0.28035332"


def conversion(bars, processing, ratio=REAL_RATIO, event_id=None, symbol="TEST", **changes):
    event = {"event_id": event_id or f"conversion-{processing}", "symbol": symbol,
             "kind": "share_conversion", "status": "synthetic",
             "processing_date": bars[processing]["date"], "ex_date": bars[processing + 1]["date"],
             "conversion_ratio": ratio, "conversion_ratio_precision": "rounded_to_8_decimal_places",
             "fractional_units": "truncated_to_whole_unit_per_holder"}
    event.update(changes)
    return event


class ShareConversionTests(unittest.TestCase):
    def test_single_conversion_divides_price_and_multiplies_volume_like_a_split(self):
        bars = bars_from([10.0] * 10 + [35.0] * 6)
        original = copy.deepcopy(bars)
        event = conversion(bars, 9)
        adjusted = split_adjust_bars(bars, [event], "TEST")
        self.assertEqual(bars, original)
        ratio = Decimal(REAL_RATIO)
        for before, after in zip(bars[:10], adjusted[:10]):
            self.assertEqual(after["close"], float(Decimal(repr(before["close"])) / ratio))
            self.assertEqual(after["volume"], float(Decimal(repr(before["volume"])) * ratio))
            self.assertEqual(after["split_adjustment_factor"], REAL_RATIO)
        self.assertEqual({row["split_adjustment_factor"] for row in adjusted[10:]}, {"1"})
        self.assertEqual(adjusted[10:][0]["close"], 35.0)
        self.assertEqual(verify_split_adjusted_bars(adjusted, [event], "TEST")[0]["kind"], "share_conversion")

    def test_validated_conversion_carries_truncation_rule_and_revalidates_unchanged(self):
        bars = bars_from([10.0] * 6)
        validated = validate_share_splits([conversion(bars, 2)], "TEST", bars)
        self.assertEqual(validated[0]["fractional_units"], "truncated_to_whole_unit_per_holder")
        self.assertEqual(validated[0]["ratio"], REAL_RATIO)
        self.assertEqual(validate_share_splits(validated, "TEST", bars), validated)

    def test_conversion_then_split_use_cumulative_factor_in_ex_date_order(self):
        bars = bars_from([12.0] * 16)
        events = [conversion(bars, 4), split(bars, 9, "1.14539")]
        adjusted = split_adjust_bars(bars, events, "TEST")
        both = Decimal(REAL_RATIO) * Decimal("1.14539")
        self.assertEqual({Decimal(r["split_adjustment_factor"]) for r in adjusted[:5]}, {both})
        self.assertEqual({r["split_adjustment_factor"] for r in adjusted[5:10]}, {"1.14539"})
        self.assertEqual({r["split_adjustment_factor"] for r in adjusted[10:]}, {"1"})
        self.assertEqual(adjusted[0]["close"], float(Decimal("12.0") / both))
        with self.assertRaises(ValueError):
            split_adjust_bars(bars, events[::-1], "TEST")

    def test_dividend_before_a_conversion_is_scaled_by_the_conversion_ratio(self):
        bars = bars_from([10.0] * 16)
        events = validate_share_splits([conversion(bars, 9)], "TEST", bars)
        scaled = scale_cash_actions_to_split_scale([dividend(bars, 3, 4, 6, "0.6")], events)
        with localcontext() as context:
            context.prec = 40
            expected = Decimal("0.6") / Decimal(REAL_RATIO)
        self.assertEqual(Decimal(scaled[0]["cash_per_unit_cny"]), expected)
        self.assertEqual(scaled[0]["split_scale_factor"], REAL_RATIO)

    def test_buy_and_hold_across_a_conversion_equals_the_economic_return(self):
        closes = [10.0] * 22 + [20.8] * 3 + [24.0] * 3
        opens = closes[:1] + closes[:-1]
        opens[22] = 20.8
        raw = bars_from(closes, opens=opens)
        events = [conversion(raw, 21, "0.5")]
        adjusted = split_adjust_bars(raw, events, "TEST")
        result = run_backtest(adjusted, CFG, splits=events, symbol="TEST", price_basis="split_only")
        bench = result["metrics"]["benchmark"]
        trade = bench["trades"][0]
        old_units = Decimal(trade["quantity"]) / Decimal("0.5")
        economic = old_units * (Decimal("0.5") * Decimal("24.0") - Decimal("10.0"))
        self.assertAlmostEqual(bench["net_profit"], float(economic), places=6)
        equity = {row["date"]: row["benchmark_equity"] for row in result["equity"]}
        self.assertAlmostEqual(equity[raw[22]["date"]] / equity[raw[21]["date"]], 20.8 / 20.0, places=9)
        info = result["split_adjustment"]
        self.assertEqual(info["fractional_rule_residue"], "excluded_from_returns")
        self.assertEqual(info["partition_scope"], "single_simulated_partition_partitioning_out_of_scope")
        row = result["metrics"]["splits"][0]
        self.assertEqual((row["kind"], row["fractional_units"], row["unit_conversion"]),
                         ("share_conversion", "truncated_to_whole_unit_per_holder",
                          "none_account_on_split_adjusted_scale"))
        text = " ".join(result["limitations"])
        for phrase in ("truncation", "partition", "NOT total-return"):
            self.assertIn(phrase, text)

    def test_conversion_with_dividend_pays_original_units_times_announced_amount(self):
        closes = [10.0] * 22 + [18.0] * 3 + [20.0] * 5
        opens = closes[:1] + closes[:-1]
        opens[25] = 20.0
        raw = bars_from(closes, opens=opens)
        events = [conversion(raw, 24, "0.5")]
        action = dividend(raw, 22, 23, 26, "0.5")
        adjusted = split_adjust_bars(raw, events, "TEST")
        result = run_backtest(adjusted, CFG, actions=[action], splits=events, symbol="TEST", price_basis="split_only")
        paid = result["metrics"]["benchmark"]["events"][0]
        old_units = Decimal(paid["registered_units"]) / Decimal("0.5")
        self.assertAlmostEqual(float(paid["amount"]), float(old_units * Decimal("0.5")), places=9)

    def test_conversion_rejections(self):
        bars = bars_from([10.0] * 16)
        good = conversion(bars, 4)
        bad = {
            "hypothetical worked-example ratio": [conversion(bars, 4, HYPOTHETICAL_RATIO)],
            "zero": [conversion(bars, 4, "0")], "negative": [conversion(bars, 4, "-0.5")],
            "float": [conversion(bars, 4, 0.28)], "nine decimals": [conversion(bars, 4, "0.280324831")],
            "missing ratio": [{k: v for k, v in good.items() if k != "conversion_ratio"}],
            "ratio key disagrees": [{**good, "ratio": "0.5"}],
            "wrong precision": [conversion(bars, 4, conversion_ratio_precision="rounded_to_5_decimal_places")],
            "2022 round-up rule": [conversion(bars, 4, fractional_units="rounded_up_to_whole_share_per_holder")],
            "no rule": [{k: v for k, v in good.items() if k != "fractional_units"}],
            "effective session not first after processing": [conversion(bars, 4, ex_date=bars[7]["date"])],
            "bad status": [conversion(bars, 4, status="issuer_notice_archived")],
        }
        for name, events in bad.items():
            with self.subTest(name), self.assertRaises(ValueError):
                split_adjust_bars(bars, events, "TEST")
        with self.assertRaises(ValueError):  # truncation does not belong to a share_split
            split_adjust_bars(bars, [split(bars, 4, "2", fractional_units="truncated_to_whole_unit_per_holder")], "TEST")
        with self.assertRaises(ValueError):  # conversion_ratio on a split is ambiguous
            split_adjust_bars(bars, [split(bars, 4, "2", conversion_ratio="0.5")], "TEST")
        adjusted = split_adjust_bars(bars, [good], "TEST")
        with self.assertRaisesRegex(ValueError, "factor"):  # supplied event disagrees with the adjusted bars
            verify_split_adjusted_bars(adjusted, [conversion(bars, 4, "0.28032484")], "TEST")
        with self.assertRaisesRegex(ValueError, "already adjusted"):
            split_adjust_bars(adjusted, [good], "TEST")
        with self.assertRaises(ValueError):
            run_backtest(bars, CFG, splits=[good], symbol="TEST")

    def test_real_2015_terms_are_pinned_and_suspended_sessions_are_not_required(self):
        days = ["2015-04-08", "2015-04-09", "2015-04-10", "2015-04-15", "2015-04-16", "2015-04-17"]
        bars = [{"date": d, "open": 2.0, "high": 2.1, "low": 1.9, "close": 2.0, "volume": 1000,
                 "symbol": "sh510500"} for d in days]
        event = {"event_id": "510500-share-conversion-2015-04-14", "symbol": "sh510500",
                 "kind": "share_conversion", "status": "synthetic", "processing_date": "2015-04-14",
                 "ex_date": "2015-04-15", "conversion_ratio": REAL_RATIO,
                 "conversion_ratio_precision": "rounded_to_8_decimal_places",
                 "fractional_units": "truncated_to_whole_unit_per_holder"}
        adjusted = split_adjust_bars(bars, [event], "sh510500")
        self.assertEqual({r["split_adjustment_factor"] for r in adjusted[:3]}, {REAL_RATIO})
        for ratio in ("0.28032484", "0.28", HYPOTHETICAL_RATIO):
            with self.subTest(ratio), self.assertRaises(ValueError):
                split_adjust_bars(bars, [{**event, "conversion_ratio": ratio}], "sh510500")
        gap = [b for b in bars if b["date"] != "2015-04-15"]  # effective session missing inside the window
        with self.assertRaises(ValueError):
            split_adjust_bars(gap, [event], "sh510500")


if __name__ == "__main__":
    unittest.main()
