"""Tests for the source resolver and the empty/truncated window guards.

The resolver is the piece that must not repeat Vibe-Trading's fallback chain: a second
hostname is not a second source, and an answering endpoint is not a permitted one.
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from marketlab import source_resolver
from marketlab.window_guard import EmptyWindow, TruncatedWindow, require_rows, require_within_cap


def write_snapshot(root: Path, symbol: str, provider: str, first: str, last: str,
                   *, status: str = "granted", name: str = "snap",
                   listing_date: str | None = None, holidays: list[str] | None = None,
                   declared_lifecycle: str | None = None) -> Path:
    directory = root / symbol / name
    directory.mkdir(parents=True)
    bars = [{"date": first, "open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0, "volume": 1},
            {"date": last, "open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0, "volume": 1}]
    body = json.dumps(bars).encode()
    import hashlib
    (directory / "bars.json").write_bytes(body)
    manifest = {"symbol": symbol, "provider": provider, "first_date": first, "last_date": last,
                "rows": 2, "bars_sha256": hashlib.sha256(body).hexdigest(), "adjustment": "none",
                "dataset_type": "ETF_OHLCV",
                "data_access_consent": {"document": {"status": status}},
                "sources": []}
    if listing_date is not None:
        manifest["listing_date"] = listing_date
    if holidays is not None:
        manifest["holidays"] = holidays
    if declared_lifecycle is not None:
        # lifecycle() takes the lower of reached and declared, so a fixture must declare the
        # state it is standing in rather than relying on granted consent alone.
        manifest["declared_lifecycle"] = declared_lifecycle
    (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return directory


def provider_records(root: Path, filename: str, symbol: str, provider: str, records: list) -> None:
    """Stand in for what an adapter recorded about a provider answer, without fetching."""
    root.mkdir(parents=True, exist_ok=True)
    (root / filename).write_text(json.dumps([{**row, "symbol": symbol, "provider": provider}
                                             for row in records]), encoding="utf-8")


TENCENT = "Tencent public chart endpoint"
SINA = "Sina Finance kline web endpoint"


class DiscoveryTests(unittest.TestCase):
    def test_discovery_filters_by_type_and_market(self):
        names = [row["source"] for row in source_resolver.discover(dataset_type="ETF_OHLCV", market="sh")]
        self.assertIn("tencent", names)
        self.assertNotIn("fred", names)
        self.assertNotIn("exchange", names)

    def test_discovery_rejects_unknown_dataset_type(self):
        with self.assertRaises(ValueError):
            source_resolver.discover(dataset_type="NOT_A_TYPE")

    def test_akshare_endpoints_record_their_own_upstream(self):
        em = source_resolver.lineage("akshare.fund_etf_hist_em", "eastmoney", established=True)
        sina = source_resolver.lineage("akshare.fund_etf_hist_sina", "sina")
        self.assertEqual(em["upstream_provider"], "eastmoney")
        self.assertEqual(em["independence_status"], "verified")
        # A separate endpoint is a separate record; sharing is not asserted for it.
        self.assertEqual(sina["upstream_provider"], "sina")
        self.assertEqual(sina["independence_status"], "unverified")

    def test_unverified_lineage_is_not_reported_as_a_shared_family(self):
        record = source_resolver.lineage("tencent", "tencent")
        self.assertEqual(record["independence_status"], "unverified")
        self.assertIn("not established", record["claim"])
        self.assertNotIn("shares", record["claim"])

    def test_unknown_provider_is_unknown_not_a_guess(self):
        self.assertEqual(source_resolver.lineage("archive", None)["independence_status"], "unknown")

    def test_discovery_records_adapter_endpoint_and_provider(self):
        rows = {row["source"]: row for row in source_resolver.discover(dataset_type="ETF_OHLCV")}
        self.assertEqual(rows["akshare.fund_etf_hist_em"]["endpoint"], "fund_etf_hist_em")
        self.assertEqual(rows["akshare.fund_etf_hist_em"]["upstream_provider"], "eastmoney")
        self.assertEqual(rows["sina"]["upstream_provider"], "sina")

    def test_credential_sources_always_declare_it(self):
        for row in source_resolver.discover():
            if row["source"] == "fred":
                self.assertEqual(row["requires_credential"], "FRED_API_KEY")


class ResolveTests(unittest.TestCase):
    def test_missing_credential_is_refused_not_used(self):
        with tempfile.TemporaryDirectory() as temp:
            report = source_resolver.resolve("fred.DGS10", dataset_type="MACRO_OBSERVATION",
                                             window=("1960-01-01", "2020-12-31"), root=temp)
            fred = next(row for row in report["ranked"] if row["source"] == "fred")
            self.assertFalse(fred["usable"])
            self.assertIn("FRED_API_KEY", fred["refusal"])

    def test_two_relay_adapters_never_pass_an_independence_check(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            write_snapshot(root, "sh510300", "Tencent public chart endpoint", "2018-01-02", "2025-12-31",
                           name="tencent")
            write_snapshot(root, "sh510300", "Sina Finance kline web endpoint", "2018-01-02", "2025-12-31",
                           name="sina")
            report = source_resolver.resolve("sh510300", dataset_type="ETF_OHLCV",
                                             window=("2018-01-01", "2025-12-31"), root=root)
            self.assertFalse(report["independent_cross_check_available"])
            self.assertEqual(report["usable_sources"], [])
            # Recorded providers differ, but that alone is not an independence verdict.
            self.assertEqual(report["independence_verdict"],
                             "no verified independent sources")

    def test_unlicensed_snapshot_is_refused_with_its_lifecycle(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            write_snapshot(root, "sh510300", "Tencent public chart endpoint", "2018-01-02", "2025-12-31",
                           status="pending")
            report = source_resolver.resolve("sh510300", dataset_type="ETF_OHLCV",
                                             window=("2018-01-01", "2025-12-31"), root=root)
            tencent = next(row for row in report["ranked"] if row["source"] == "tencent")
            self.assertFalse(tencent["usable"])
            self.assertIn("DISCOVERED", tencent["refusal"])

    def test_snapshot_that_ends_before_the_window_is_not_coverage(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            write_snapshot(root, "sh510300", "Tencent public chart endpoint", "2018-01-02", "2020-12-31")
            report = source_resolver.resolve("sh510300", dataset_type="ETF_OHLCV",
                                             window=("2018-01-01", "2025-12-31"), root=root)
            tencent = next(row for row in report["ranked"] if row["source"] == "tencent")
            self.assertFalse(tencent["covers_window"])

    def test_window_that_runs_backwards_is_refused(self):
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaises(ValueError):
                source_resolver.resolve("sh510300", dataset_type="ETF_OHLCV",
                                        window=("2021-01-01", "2020-12-31"), root=temp)


class WindowGuardTests(unittest.TestCase):
    def test_empty_window_is_a_failure_naming_the_window(self):
        with self.assertRaises(EmptyWindow) as caught:
            require_rows([], window=("2010-01-01", "2010-12-31"), provider="Tencent",
                         listing_date="2012-05-28")
        self.assertIn("2010-01-01..2010-12-31", str(caught.exception))

    def test_rows_pass_through(self):
        self.assertEqual(require_rows([{"date": "2020-01-02"}], window=("2020-01-01", "2020-01-31"),
                                      provider="Tencent"), [{"date": "2020-01-02"}])

    def test_reaching_the_cap_is_truncation(self):
        require_within_cap(639, cap=640, window=("2020-01-01", "2020-12-31"), provider="Tencent")
        with self.assertRaises(TruncatedWindow):
            require_within_cap(640, cap=640, window=("2020-01-01", "2020-12-31"), provider="Tencent")


if __name__ == "__main__":
    unittest.main()


class GapDiagnosisTests(unittest.TestCase):
    """Each gap must name its own cause; one sentence for seven facts is how a gap gets read
    as coverage."""

    def resolve(self, root, **kwargs):
        options = {"dataset_type": "ETF_OHLCV", "window": ("2010-01-01", "2020-12-31"), "root": root}
        options.update(kwargs)
        return source_resolver.resolve("sh510300", **options)

    def only(self, report, source):
        return next(row for row in report["ranked"] if row["source"] == source)

    def test_pre_listing_window_is_reported_as_pre_listing(self):
        with tempfile.TemporaryDirectory() as temp:
            report = self.resolve(temp, window=("2010-01-01", "2012-05-27"),
                                  listing_date="2012-05-28")
            self.assertEqual(report["coverage_status"], "PRE_LISTING_ONLY")
            self.assertEqual(report["next_action"], "NONE")
            self.assertEqual(report["pre_listing_window"], ["2010-01-01", "2012-05-27"])
            self.assertIsNone(report["effective_window"])

    def test_window_crossing_the_listing_is_split(self):
        with tempfile.TemporaryDirectory() as temp:
            report = self.resolve(temp, listing_date="2012-05-28")
            self.assertEqual(report["listing_source"], "caller")
            self.assertEqual(report["pre_listing_window"], ["2010-01-01", "2012-05-27"])
            self.assertEqual(report["effective_window"], ["2012-05-28", "2020-12-31"])
            self.assertEqual(report["effective_start"], "2012-05-28")

    def test_unstated_listing_is_unknown_not_guessed(self):
        with tempfile.TemporaryDirectory() as temp:
            report = self.resolve(temp)
            self.assertIsNone(report["listing_date"])
            self.assertEqual(report["listing_source"], "unknown")
            self.assertIsNone(report["pre_listing_window"])
            self.assertEqual(report["effective_window"], ["2010-01-01", "2020-12-31"])

    def test_listing_date_from_an_archived_manifest_is_used_and_labelled(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            write_snapshot(root, "sh510300", TENCENT, "2012-05-28", "2020-12-31",
                           listing_date="2012-05-28", declared_lifecycle="LICENSED_RESEARCH")
            report = self.resolve(root)
            self.assertEqual(report["listing_date"], "2012-05-28")
            self.assertEqual(report["listing_source"], "archived manifest")

    def test_partial_coverage_names_the_missing_window(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            write_snapshot(root, "sh510300", TENCENT, "2012-05-28", "2016-12-31",
                           declared_lifecycle="LICENSED_RESEARCH")
            tencent = self.only(self.resolve(root, listing_date="2012-05-28"), "tencent")
            self.assertIn("local_partial_coverage", tencent["reasons"])
            self.assertEqual(tencent["missing_windows"], [["2016-12-31", "2020-12-31"]])
            self.assertEqual(tencent["next_action"], "FETCH_MISSING_WINDOW")

    def test_unprobed_upstream_is_not_reported_as_missing_data(self):
        with tempfile.TemporaryDirectory() as temp:
            report = self.resolve(temp)
            akshare = self.only(report, "akshare.fund_etf_hist_em")
            self.assertEqual(akshare["reasons"], ["upstream_not_probed"])
            self.assertEqual(akshare["next_action"], "PROBE_UPSTREAM_UNDER_PERMISSION")
            self.assertEqual(report["coverage_status"], "COVERAGE_UNKNOWN")
            self.assertNotIn("no local snapshot covers the requested window",
                             json.dumps(report, ensure_ascii=False))

    def test_recorded_http_refusal_is_access_blocked(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            provider_records(root, source_resolver.REFUSALS_FILE, "sh510300", "tencent",
                             [{"http_status": 412, "window": ["2010-01-01", "2020-12-31"]}])
            tencent = self.only(self.resolve(root), "tencent")
            self.assertIn("access_blocked", tencent["reasons"])
            self.assertEqual(tencent["next_action"], "ESCALATE_PROVIDER")

    def test_recorded_empty_window_is_empty_result(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            provider_records(root, source_resolver.EMPTY_WINDOWS_FILE, "sh510300", "tencent",
                             [{"window": ["2010-01-01", "2012-05-27"], "http_status": 200}])
            tencent = self.only(self.resolve(root, window=("2010-01-01", "2012-05-27")), "tencent")
            self.assertIn("empty_result", tencent["reasons"])
            self.assertEqual(tencent["next_action"], "CHECK_PROVIDER_HISTORY")

    def test_present_but_unlicensed_snapshot_is_unpermitted_not_missing(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            write_snapshot(root, "sh510300", TENCENT, "2012-05-28", "2020-12-31", status="pending",
                           declared_lifecycle="LICENSED_RESEARCH")
            tencent = self.only(self.resolve(root), "tencent")
            self.assertIn("unpermitted", tencent["reasons"])
            self.assertNotIn("local_partial_coverage", tencent["reasons"])
            self.assertEqual(tencent["next_action"], "REQUEST_CONSENT")

    def test_unlicensed_snapshot_code_still_refuses_without_creating_directories(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            write_snapshot(root, "sh510300", TENCENT, "2012-05-28", "2020-12-31", status="deny")
            report = self.resolve(root)
            self.assertEqual(report["usable_sources"], [])
            before = sorted(p.name for p in root.rglob("*"))
            self.resolve(root)
            self.assertEqual(sorted(p.name for p in root.rglob("*")), before)

    def test_unverified_independence_is_flagged_even_when_usable(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            write_snapshot(root, "sh510300", TENCENT, "2012-05-28", "2020-12-31",
                           name="tencent")
            # A licensed snapshot whose manifest records a compared second source.
            snap = root / "sh510300" / "tencent"
            manifest = json.loads((snap / "manifest.json").read_text(encoding="utf-8"))
            manifest["cross_verification"] = {"second_source": "Sina", "compared_sessions": 100}
            manifest["declared_lifecycle"] = "LICENSED_RESEARCH"
            (snap / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
            report = self.resolve(
                root, window=("2012-05-28", "2020-12-31"), listing_date="2012-05-28")
            tencent = self.only(report, "tencent")
            self.assertIn("independence_unverified", tencent["reasons"])
            self.assertEqual(report["independence_verdict"], "no verified independent sources")

    def test_candidate_sessions_are_flagged_unverified_and_declared_holidays_removed(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            # 2019-01-01 is a Tuesday; declaring it a holiday must remove it from candidates.
            write_snapshot(root, "sh510300", TENCENT, "2019-01-01", "2019-01-07",
                           status="pending", holidays=["2019-01-01"],
                           declared_lifecycle="LICENSED_RESEARCH")
            tencent = self.only(self.resolve(root, window=("2019-01-01", "2019-01-07")), "tencent")
            self.assertNotIn("2019-01-01", tencent["candidate_sessions"])
            self.assertIn("2019-01-02", tencent["candidate_sessions"])
            self.assertEqual(tencent["missing_sessions"], [])
            self.assertFalse(tencent["missing_sessions_verified"])

    def test_no_exchange_calendar_means_no_verified_missing_sessions(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            write_snapshot(root, "sh510300", TENCENT, "2012-05-28", "2020-12-31", status="pending",
                           declared_lifecycle="LICENSED_RESEARCH")
            report = self.resolve(root)
            self.assertEqual(report["calendar_source"], "none")
            self.assertEqual(report["missing_sessions"], [])
            self.assertFalse(report["missing_sessions_verified"])
            self.assertIn("待核对", report["calendar_note"])

    def test_diagnosis_never_fetches_or_creates_state(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            before = set(root.rglob("*"))
            report = self.resolve(root)
            self.assertEqual(set(root.rglob("*")), before)
            self.assertEqual(report["usable_sources"], [])


class LifecycleRankTests(unittest.TestCase):
    """A snapshot past LICENSED_RESEARCH must not be dropped by an equality check."""

    def test_cross_verified_snapshot_is_admitted(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            snap = write_snapshot(root, "sh510300", TENCENT, "2012-05-28", "2020-12-31",
                                  declared_lifecycle="CROSS_VERIFIED")
            manifest = json.loads((snap / "manifest.json").read_text(encoding="utf-8"))
            manifest["cross_verification"] = {"second_source": "Sina", "compared_sessions": 900}
            (snap / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
            report = source_resolver.resolve("sh510300", dataset_type="ETF_OHLCV",
                                             window=("2012-05-28", "2020-12-31"), root=root,
                                             listing_date="2012-05-28")
            tencent = next(row for row in report["ranked"] if row["source"] == "tencent")
            self.assertEqual(tencent["lifecycle"], "CROSS_VERIFIED")
            self.assertNotIn("unpermitted", tencent["reasons"])
            self.assertNotIn("local_partial_coverage", tencent["reasons"])

    def test_higher_rank_still_requires_granted_consent_and_scope(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            write_snapshot(root, "sh510300", TENCENT, "2012-05-28", "2016-12-31", status="pending",
                           declared_lifecycle="PERFORMANCE_ELIGIBLE")
            tencent = next(row for row in source_resolver.resolve(
                "sh510300", dataset_type="ETF_OHLCV", window=("2012-05-28", "2020-12-31"),
                root=root)["ranked"] if row["source"] == "tencent")
            self.assertEqual(tencent["lifecycle"], "QUALITY_CHECKED")
            self.assertIn("unpermitted", tencent["reasons"])
            self.assertEqual(tencent["missing_windows"], [])
