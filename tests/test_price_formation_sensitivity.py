"""Synthetic fixtures ONLY: these check arithmetic and guards, never real market conclusions."""
import copy
import csv
import hashlib
import json
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

from marketlab import price_formation_learning as learning
from marketlab import price_formation_sensitivity as sens


def bar(day, close, open_=None, volume=1000.0):
    open_ = close if open_ is None else open_
    return {"date": day, "open": open_, "high": max(open_, close) + 0.5,
            "low": min(open_, close) - 0.5, "close": close, "volume": volume}


def consecutive(start, closes, **kwargs):
    first = date.fromisoformat(start)
    return [bar((first + timedelta(days=i)).isoformat(), c, **kwargs) for i, c in enumerate(closes)]


def cash(symbol, ex, event_id="c"):
    return {"event_id": event_id, "symbol": symbol, "kind": "cash_distribution",
            "registration_date": "2019-01-01", "ex_date": ex, "payment_date": ex}


class EventTests(unittest.TestCase):
    def test_ex_dates_come_only_from_in_window_cash_events_of_the_symbol(self):
        events = [cash("sh510300", "2019-12-11"), cash("sh510300", "2019-01-16"),
                  cash("sh510300", "2022-01-19"), cash("sh510300", "2018-01-23"),
                  cash("sh510500", "2020-06-01"),
                  {"event_id": "s", "symbol": "sh510300", "kind": "share_split", "ex_date": "2020-02-03"}]
        self.assertEqual(sens.ex_dates_in_window(events, "sh510300"), ["2019-01-16", "2019-12-11"])
        self.assertEqual(sens.ex_dates_in_window(events, "sh510500"), ["2020-06-01"])
        self.assertEqual(sens.ex_dates_in_window([], "sh510300"), [])

    def test_non_cash_events_touching_the_window_are_listed(self):
        events = [{"event_id": "split22", "symbol": "sh510500", "kind": "share_split",
                   "processing_date": "2022-08-26", "effective_next_session": "2022-08-29"},
                  {"event_id": "conv15", "symbol": "sh510500", "kind": "share_conversion",
                   "registration_date": "2015-04-13", "ex_date": "2015-04-14",
                   "processing_date": "2015-04-14", "effective_next_session": "2015-04-15"},
                  {"event_id": "inside", "symbol": "sh510500", "kind": "share_split",
                   "processing_date": "2020-03-02", "effective_next_session": "2020-03-03"},
                  cash("sh510500", "2020-06-01")]
        self.assertEqual(sens.non_cash_events_in_window(events, "sh510500"), ["inside"])
        self.assertEqual(sens.non_cash_events_in_window(events[:2], "sh510500"), [])


class MaskingAndCalendarTests(unittest.TestCase):
    def test_mask_around_replaces_rows_with_none_without_mutating_input(self):
        bars = consecutive("2020-01-01", [10.0 + i for i in range(10)])
        original = copy.deepcopy(bars)
        masked = sens.mask_around(bars, ["2020-01-05"], 1, 1)
        self.assertEqual(bars, original)
        self.assertEqual([i for i, b in enumerate(masked) if b is None], [3, 4, 5])
        self.assertEqual([i for i, b in enumerate(sens.mask_around(bars, ["2020-01-05"], 0, 1)) if b is None], [4, 5])
        self.assertEqual([i for i, b in enumerate(sens.mask_around(bars, ["2020-01-02"], 2, 2)) if b is None], [0, 1, 2, 3])
        # An ex_date without its own row uses the first later row; one past the data masks nothing.
        gappy = [b for b in bars if b["date"] != "2020-01-05"]
        self.assertEqual(sum(b is None for b in sens.mask_around(gappy, ["2020-01-05"], 0, 0)), 1)
        self.assertEqual(sens.mask_around(bars, ["2030-01-01"], 2, 2), bars)

    def test_calendar_rules_break_adjacency_instead_of_bridging(self):
        # Wed 2020-01-01 .. Thu 02, Fri 03, Mon 06 (weekend), Tue 07, then Fri 10 (2 missing weekdays), Mon 20 (long gap)
        days = ["2020-01-01", "2020-01-02", "2020-01-03", "2020-01-06", "2020-01-07", "2020-01-10", "2020-01-20"]
        bars = [bar(d, 10.0 + i) for i, d in enumerate(days)]
        def separators(rule):
            return [i for i, b in enumerate(sens.break_calendar(bars, rule)) if b is None]
        self.assertEqual(separators("consecutive_weekdays_only"), [5, 7])
        out = sens.break_calendar(bars, "no_gap_over_1_calendar_day")
        self.assertEqual([b["date"] if b else None for b in out],
                         ["2020-01-01", "2020-01-02", "2020-01-03", None, "2020-01-06", "2020-01-07", None,
                          "2020-01-10", None, "2020-01-20"])
        out = sens.break_calendar(bars, "no_gap_over_3_calendar_days")
        self.assertEqual([b["date"] if b else None for b in out],
                         ["2020-01-01", "2020-01-02", "2020-01-03", "2020-01-06", "2020-01-07", "2020-01-10",
                          None, "2020-01-20"])
        with self.assertRaises(ValueError):
            sens.break_calendar(bars, "unknown")
        self.assertEqual([b for b in bars if b is None], [])


class ComparisonTests(unittest.TestCase):
    def test_threshold_is_declared_before_results_and_applied_strictly(self):
        self.assertEqual(sens.RELATIVE_CHANGE_THRESHOLD, 0.10)
        self.assertIn("declared before", sens.THRESHOLD_NOTE)
        base = 1.0
        self.assertFalse(sens.compare(base, 1.09)["flag"])
        self.assertFalse(sens.compare(base, 1.099)["flag"])
        self.assertTrue(sens.compare(base, 1.101)["flag"])
        self.assertTrue(sens.compare(base, 0.899)["flag"])
        flipped = sens.compare(0.5, -0.01)
        self.assertTrue(flipped["sign_changed"] and flipped["flag"])
        same = sens.compare(0.5, 0.5)
        self.assertEqual((same["absolute_change"], same["relative_change"], same["flag"]), (0.0, 0.0, False))
        self.assertAlmostEqual(sens.compare(-2.0, -1.0)["relative_change"], 0.5)

    def test_undefined_values_are_flagged_not_hidden(self):
        self.assertTrue(sens.compare(1.0, None)["flag"])
        self.assertTrue(sens.compare(None, 1.0)["flag"])
        self.assertIsNone(sens.compare(None, None)["relative_change"])
        zero = sens.compare(0.0, 0.2)
        self.assertIsNone(zero["relative_change"])
        self.assertTrue(zero["flag"])
        self.assertFalse(sens.compare(0.0, 0.0)["flag"])


class StudyVariantTests(unittest.TestCase):
    def test_study_a_ex_date_masking_drops_exactly_the_touching_pairs(self):
        closes = [100.0 + (i % 3) for i in range(40)]
        opens = closes[:1] + [c + 0.1 for c in closes[:-1]]  # constant +0.1 gap
        bars = [bar(d["date"], c, o) for d, c, o in zip(consecutive("2020-01-01", closes), closes, opens)]
        result = sens.study_sensitivity(0, bars, ["2020-01-20"])
        base = result["baseline"]
        self.assertEqual(base["n"], 39)
        self.assertEqual(result["variants"]["ex_date_and_next_session_excluded"]["n"], 36)
        self.assertEqual(result["variants"]["ex_date_and_next_session_excluded"]["dropped"], 3)
        self.assertEqual(result["variants"]["ex_date_pm1_excluded"]["dropped"], 4)
        self.assertEqual(result["variants"]["ex_date_pm2_excluded"]["dropped"], 6)

    def test_study_a_outlier_gap_on_the_ex_date_can_flip_the_sign_and_is_flagged(self):
        closes = [100.0] * 30
        opens = [100.0] + [100.01] * 29
        opens[15] = 90.0  # a mechanical ex-date drop dominates the mean
        bars = [bar(d, c, o) for (d, c, o) in zip([b["date"] for b in consecutive("2020-01-01", closes)], closes, opens)]
        result = sens.study_sensitivity(0, bars, ["2020-01-16"])
        self.assertLess(result["baseline"]["headline"], 0)
        variant = result["variants"]["ex_date_and_next_session_excluded"]
        self.assertGreater(variant["headline"], 0)
        self.assertTrue(variant["change"]["sign_changed"])
        self.assertIn("ex_date_and_next_session_excluded", result["flagged_variants"])
        self.assertTrue(result["any_flag"])

    def test_study_b_context_masking_follows_the_21_close_window(self):
        closes = [100.0 + ((i * 7) % 5) for i in range(60)]
        bars = consecutive("2020-01-01", closes)
        result = sens.study_sensitivity(1, bars, ["2020-01-31"])  # row index 30
        self.assertEqual(result["baseline"]["n"], 39)
        self.assertEqual(result["variants"]["ex_date_and_next_session_excluded"]["n"], 16)
        self.assertEqual(set(result["baseline"]["detail"]), {"n_below_1pct", "n_at_or_above_1pct"})

    def test_study_c_and_d_headlines_and_calendar_counts(self):
        closes = [100.0 + (i % 4) * 0.5 for i in range(30)]
        volumes = [1000.0 + 10 * (i % 4) for i in range(30)]
        bars = [bar(b["date"], c, volume=v) for b, c, v in zip(consecutive("2020-01-01", closes), closes, volumes)]
        c = sens.study_sensitivity(2, bars, [])
        self.assertEqual(c["baseline"]["name"], "volume_vs_abs_fraction_change_pearson")
        self.assertEqual(c["baseline"]["n"], 29)
        d = sens.study_sensitivity(3, bars, [])
        self.assertEqual(d["baseline"]["name"], "t2_vs_t1_open_mean")
        self.assertEqual(d["baseline"]["n"], 28)
        for study in (c, d):  # no events: ex-date variants equal baseline, flagged nothing
            self.assertEqual(study["variants"]["ex_date_pm2_excluded"]["dropped"], 0)
        # Calendar days only: every adjacent pair is 1 day apart, so no calendar rule drops anything.
        self.assertEqual({v["dropped"] for k, v in c["variants"].items() if k.startswith("no_gap")}, {0})
        # The weekday rule also drops Saturday/Sunday rows that have no weekday predecessor.
        self.assertGreater(c["variants"]["consecutive_weekdays_only"]["dropped"], 0)

    def test_weekend_rows_are_dropped_by_the_strict_calendar_rules_with_counts(self):
        days = [d for d in (date(2020, 1, 1) + timedelta(days=i) for i in range(30)) if d.weekday() < 5]
        bars = [bar(d.isoformat(), 100.0 + (i % 3)) for i, d in enumerate(days)]
        result = sens.study_sensitivity(0, bars, [])
        weekend_pairs = sum(1 for a, b in zip(days, days[1:]) if (b - a).days == 3)
        self.assertGreater(weekend_pairs, 0)
        v = result["variants"]
        self.assertEqual(v["consecutive_weekdays_only"]["dropped"], 0)
        self.assertEqual(v["no_gap_over_3_calendar_days"]["dropped"], 0)
        self.assertEqual(v["no_gap_over_1_calendar_day"]["dropped"], weekend_pairs)

    def test_pure_and_deterministic(self):
        bars = consecutive("2020-01-01", [100.0 + (i % 5) for i in range(40)])
        original = copy.deepcopy(bars)
        first = sens.study_sensitivity(0, bars, ["2020-01-20"])
        self.assertEqual(first, sens.study_sensitivity(0, bars, ["2020-01-20"]))
        self.assertEqual(bars, original)
        json.dumps(first, allow_nan=False)


class BuildReportTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.repo = Path(temporary.name).resolve()
        self.data = self.repo / "synthetic_data"
        consent_path = self.repo / learning.CONSENT
        consent_path.parent.mkdir(parents=True)
        consent_path.write_text(json.dumps({
            "schema_version": 1, "status": "granted", "provider": "baostock",
            "symbols": ["sh.510300", "sh.510500"], "data_start": "2012-01-01", "data_end": "2025-12-31",
            "local_raw_storage": True, "derived_historical_use": True, "redistribution": False,
            "external_model_processing": False,
            "permitted_purposes": ["local_historical_research", "derived_historical_use"],
            "retention_until": "2099-01-01",
            "license_or_permission_reference": "SYNTHETIC TEST ONLY; not real rights or market evidence"}))
        fields = ["date", "symbol", "group", "market", "tradestatus", "open", "high", "low", "close", "volume"]
        digests = {}
        for code in learning.SYMBOLS:
            path = self.data / "daily/raw" / (code + ".csv")
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("w", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=fields)
                writer.writeheader()
                for i in range(60):
                    writer.writerow({"date": (date(2019, 1, 1) + timedelta(days=i)).isoformat(), "symbol": code,
                                     "group": "etf", "market": "SH", "tradestatus": "1",
                                     "open": 100 + i + .25, "high": 101 + i + .25, "low": 99 + i,
                                     "close": 100 + i, "volume": 1000 + 10 * ((i * 7) % 11)})
            digests[code] = hashlib.sha256(path.read_bytes()).hexdigest()
        patcher = patch.object(learning, "EXPECTED_SHA256", digests)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.events = self.repo / "events.json"
        self.events.write_text(json.dumps({"events": [cash("sh510300", "2019-02-01")]}))

    def test_report_covers_four_studies_two_symbols_and_labels_scope(self):
        report = sens.build_sensitivity(self.repo, self.data, self.events)
        self.assertEqual(set(report["studies"]), set(learning.TASKS))
        for study in report["studies"].values():
            self.assertEqual(set(study), {"sh.510300", "sh.510500"})
        self.assertEqual(report["ex_dates"], {"sh.510300": ["2019-02-01"], "sh.510500": []})
        self.assertEqual(report["non_cash_events_in_window"], {"sh.510300": [], "sh.510500": []})
        self.assertEqual(report["threshold"]["relative"], 0.10)
        self.assertEqual((report["network_calls"], report["new_market_backtests"]), (0, 0))
        self.assertFalse(report["persisted_to_research_memory"])
        self.assertEqual(report["window"], list(learning.WINDOW))
        text = " ".join(report["labels"])
        for phrase in ("descriptive sensitivity", "not causal", "no trading edge", "No certified calendar"):
            self.assertIn(phrase, text)
        self.assertEqual(report, sens.build_sensitivity(self.repo, self.data, self.events))
        json.dumps(report, allow_nan=False)
        markdown = sens.render_markdown(report)
        for phrase in ("descriptive sensitivity", "ex_date_pm2_excluded", "sh.510300", "NOT"):
            self.assertIn(phrase, markdown)

    def test_changed_hash_or_missing_consent_stops_before_results(self):
        (self.data / "daily/raw/510300.csv").write_bytes(b"tampered")
        with self.assertRaises(ValueError):
            sens.build_sensitivity(self.repo, self.data, self.events)
        (self.repo / learning.CONSENT).unlink()
        with self.assertRaises((OSError, ValueError)):
            sens.build_sensitivity(self.repo, self.data, self.events)


if __name__ == "__main__":
    unittest.main()
