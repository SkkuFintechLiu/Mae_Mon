"""Coverage, independence and difference reporting for a declared second price source."""
import json
from pathlib import Path
import tempfile
import unittest

from marketlab.reconciliation import (bar_digest, compare, evaluate_coverage,
                                      snapshot_declaration)

WINDOW = {"start": "2024-01-02", "end": "2024-01-05"}
DAYS = ["2024-01-02", "2024-01-03", "2024-01-04", "2024-01-05"]


def source(name, kind="public_web_endpoint", provider="web.ifzq.gtimg.cn",
           permitted=False, start=DAYS[0], end=DAYS[-1], symbol="sh510300"):
    return {"name": name, "kind": kind, "provider": provider, "symbol": symbol,
            "first_date": start, "last_date": end, "bars_sha256": f"hash-{name}",
            "permitted": permitted}


def bars(days=DAYS, close=10.0):
    return [{"date": day, "open": close, "high": close + 0.2, "low": close - 0.2,
             "close": close, "volume": 1000} for day in days]


class EvaluateCoverageTests(unittest.TestCase):
    def test_two_free_web_endpoints_are_one_relay_family_not_independent(self):
        report = evaluate_coverage({"sources": [source("tencent"), source(
            "eastmoney", provider="push2his.eastmoney.com")]}, WINDOW, "sh510300")
        self.assertFalse(report["performance_eligible"])
        self.assertEqual(report["shared_origin_groups"], ["public_web_aggregator"])
        self.assertEqual(report["distinct_covered_origins"], 1)

    def test_licensed_provider_and_web_endpoint_count_as_distinct_origins(self):
        report = evaluate_coverage({"sources": [
            source("tencent"),
            source("venue", kind="provider_licensed", provider="sseinfo.com", permitted=True)]},
            WINDOW, "sh510300")
        self.assertTrue(report["performance_eligible"])
        self.assertEqual(report["performance_basis"], "licensed_source_covers_window")
        self.assertEqual(report["distinct_covered_origins"], 2)

    def test_a_licensed_source_that_misses_the_window_grants_nothing(self):
        partial = source("venue", kind="provider_licensed", provider="sseinfo.com",
                         permitted=True, start="2024-01-03")
        report = evaluate_coverage({"sources": [source("tencent"), partial]}, WINDOW, "sh510300")
        self.assertFalse(report["performance_eligible"])
        self.assertEqual(report["performance_basis"], "no_permitted_source_covers_window")
        self.assertEqual([row["covers_window"] for row in report["sources"]], [True, False])

    def test_declarations_must_be_explicit_and_consistent(self):
        cases = [
            ({}, "explicit source list"), ({"sources": []}, "explicit source list"),
            ({"sources": "tencent"}, "explicit source list"),
            ({"sources": [source("a"), source("a")]}, "unique"),
            ({"sources": [source("a", kind="blog")]}, "kind"),
            ({"sources": [{**source("a"), "provider": " "}]}, "provider"),
            ({"sources": [source("a", symbol="sh510500")]}, "symbol mismatch"),
            ({"sources": [source("a"), "tencent"]}, "dict"),
        ]
        for comparison, message in cases:
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                evaluate_coverage(comparison, WINDOW, "sh510300")
        for window in ({"start": "2024-01-05", "end": "2024-01-02"}, {"start": "20240102", "end": DAYS[-1]},
                       {"start": None, "end": DAYS[-1]}, None):
            with self.subTest(window=window), self.assertRaises(ValueError):
                evaluate_coverage({"sources": [source("a")]}, window, "sh510300")


class CompareTests(unittest.TestCase):
    def test_identical_sources_report_no_differences(self):
        report = compare(bars(), bars(), window=WINDOW)
        self.assertEqual(report["difference_count"], 0)
        self.assertEqual(report["shared_dates"], len(DAYS))
        self.assertFalse(report["prices_merged"])

    def test_differences_are_reported_never_merged(self):
        other = bars()
        other[1]["close"] = 10.5
        report = compare(bars(), other, window=WINDOW)
        self.assertEqual(report["difference_count"], 1)
        self.assertEqual(report["differences"][0], {"date": DAYS[1], "field": "close", "primary": 10.0,
                                                   "secondary": 10.5, "relative": 0.05})
        self.assertFalse(report["prices_merged"])
        self.assertTrue(report["note"].startswith("只报告差异"))

    def test_missing_dates_are_listed_not_filled(self):
        report = compare(bars(), bars(days=DAYS[1:]), window=WINDOW)
        self.assertEqual(report["missing_in_secondary"], [DAYS[0]])
        self.assertEqual(report["missing_in_primary"], [])

    def test_window_bounds_the_comparison_and_bad_input_fails_closed(self):
        widened = bars() + [{"date": "2024-01-08", "open": 10, "high": 10, "low": 10,
                             "close": 10, "volume": 1}]
        self.assertEqual(compare(widened, bars(), window=WINDOW)["shared_dates"], len(DAYS))
        for left, right in ((bars(), []), ([], bars()), (bars(), [dict(bars()[0])] * 2),
                            (bars(), [{**bars()[0], "close": "10.0"}] + bars()[1:]),
                            (bars(), [{**bars()[0], "date": "20240102"}] + bars()[1:])):
            with self.subTest(right=right[:1]), self.assertRaises(ValueError):
                compare(left, right, window=WINDOW)
        with self.assertRaisesRegex(ValueError, "share no dates"):
            compare(bars(), bars(days=["2024-02-01", "2024-02-02"]), window=WINDOW)


class SnapshotDeclarationTests(unittest.TestCase):
    def test_declaration_reads_manifests_and_defaults_to_unpermitted(self):
        with tempfile.TemporaryDirectory() as folder:
            for name, symbol, provider in (("a", "sh510300", "web.ifzq.gtimg.cn"),
                                           ("b", "sh510300", "push2his.eastmoney.com")):
                (Path(folder) / name).mkdir()
                (Path(folder) / name / "manifest.json").write_text(json.dumps({
                    "symbol": symbol, "provider": provider, "first_date": DAYS[0],
                    "last_date": DAYS[-1], "bars_sha256": f"sha-{name}"}))
            declared = snapshot_declaration(Path(folder) / "a", Path(folder) / "b")
            report = evaluate_coverage(declared, WINDOW, "sh510300")
        self.assertEqual([row["name"] for row in report["sources"]], ["primary", "secondary"])
        self.assertEqual([row["permitted"] for row in report["sources"]], [False, False])
        self.assertEqual(report["shared_origin_groups"], ["public_web_aggregator"])
        self.assertFalse(report["performance_eligible"])

    def test_bar_digest_is_stable_and_price_sensitive(self):
        self.assertEqual(bar_digest(bars()), bar_digest([dict(bar) for bar in bars()]))
        changed = [dict(bar) for bar in bars()]
        changed[-1]["close"] = 11.0
        self.assertNotEqual(bar_digest(bars()), bar_digest(changed))


if __name__ == "__main__":
    unittest.main()
