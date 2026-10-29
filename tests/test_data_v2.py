"""Tests for the data contract matrix, the derived artefacts, and their refusals.

Everything here runs on temporary fixtures except one opt-in check against the real archive.
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from marketlab import contracts, coverage


def bars(rows: list[tuple[str, float, float, float, float, float]]) -> list[dict]:
    return [{"date": day, "open": open_, "high": high, "low": low, "close": close, "volume": volume}
            for day, open_, high, low, close, volume in rows]


DAILY = [("2024-01-02", 10.0, 11.0, 9.0, 10.5, 100.0),
         ("2024-01-03", 10.5, 12.0, 10.0, 11.0, 120.0)]


def snapshot(root: Path, symbol: str, adjustment: str, series: list[dict],
             provider: str = "Tencent public chart endpoint", declared: str = "DISCOVERED",
             consent: dict | None = None) -> Path:
    """Write a minimal but hash-consistent snapshot; every field the scanner reads is present."""
    directory = root / symbol
    directory.mkdir(parents=True)
    body = (json.dumps(series, ensure_ascii=False) + "\n").encode()
    (directory / "bars.json").write_bytes(body)
    (directory / "raw.json").write_bytes(b"raw\n")
    import hashlib
    (directory / "manifest.json").write_text(json.dumps({
        "symbol": symbol, "provider": provider, "adjustment": adjustment,
        "first_date": series[0]["date"], "last_date": series[-1]["date"], "rows": len(series),
        "bars_sha256": hashlib.sha256(body).hexdigest(),
        "sources": [{"file": "raw.json", "sha256": hashlib.sha256(b"raw\n").hexdigest()}],
        "declared_lifecycle": declared,
        "data_access_consent": {"document": consent or {"status": "pending"}}}, ensure_ascii=False),
        encoding="utf-8")
    return directory


class DatasetTypeTests(unittest.TestCase):
    def test_type_follows_economic_meaning_not_the_file_name(self):
        self.assertEqual(contracts.dataset_type_for("idxCSI300", "not_applicable"), "EQUITY_INDEX")
        self.assertEqual(contracts.dataset_type_for("sh510300", "none"), "ETF_OHLCV")
        self.assertEqual(contracts.dataset_type_for("sh510300", "qfq"), "ETF_OHLCV_QFQ")
        self.assertEqual(contracts.dataset_type_for("ash000027", "qfq"), "EQUITY_OHLCV_QFQ")
        with self.assertRaises(ValueError):
            contracts.dataset_type_for("sh510300", None)

    def test_qfq_and_price_index_need_no_performance_permission(self):
        self.assertTrue(contracts.performance_permission_required("ETF_OHLCV"))
        self.assertFalse(contracts.performance_permission_required("ETF_OHLCV_QFQ"))
        self.assertFalse(contracts.performance_permission_required("EQUITY_INDEX"))

    def test_yield_is_validated_as_a_level_not_as_ohlc(self):
        contracts.validate_window([{"date": "2024-01-02", "value": 1.85}], "INTEREST_RATE_YIELD")
        with self.assertRaises(ValueError):
            contracts.validate_window([{"date": "2024-01-02", "value": 1e6}], "INTEREST_RATE_YIELD")
        with self.assertRaises(ValueError):
            contracts.validate_window([{"date": "2024-01-02", "value": -0.5}], "FX_QUOTE")
        with self.assertRaises(ValueError):
            contracts.validate_window(bars(DAILY), "INTEREST_RATE_YIELD")

    def test_bad_ohlc_and_bad_dates_are_rejected(self):
        with self.assertRaises(ValueError):
            contracts.validate_window(bars([("2024-01-02", 10.0, 10.2, 9.0, 10.5, 1.0)]), "ETF_OHLCV")
        with self.assertRaises(ValueError):
            contracts.validate_window(bars(DAILY[::-1]), "ETF_OHLCV")

    def test_lifecycle_is_the_minimum_of_the_evidence(self):
        self.assertEqual(contracts.lifecycle(declared="RESEARCH_ELIGIBLE", fetched=False,
                                             quality=None, permission=None, independence=None),
                         contracts.DISCOVERED)
        self.assertEqual(contracts.lifecycle(declared="PERFORMANCE_ELIGIBLE", fetched=True,
                                             quality="pass", permission="pending",
                                             independence="verified"), contracts.QUALITY_CHECKED)
        self.assertEqual(contracts.lifecycle(declared="PERFORMANCE_ELIGIBLE", fetched=True,
                                             quality="pass", permission="granted",
                                             independence="unverified"), contracts.LICENSED_RESEARCH)
        self.assertEqual(contracts.lifecycle(declared="RESEARCH_ELIGIBLE", fetched=True,
                                             quality="fail", permission="granted",
                                             independence="verified"), contracts.FETCHED)
        self.assertEqual(contracts.lifecycle(declared="QUALITY_CHECKED", fetched=True,
                                             quality="pass", permission="granted",
                                             independence="verified"), contracts.QUALITY_CHECKED)
        self.assertEqual(contracts.lifecycle(declared="CROSS_VERIFIED", fetched=True,
                                             quality="pass", permission="granted",
                                             independence="verified"), contracts.CROSS_VERIFIED)
        self.assertEqual(contracts.lifecycle(declared="RESEARCH_ELIGIBLE", fetched=True,
                                             quality="pass", permission="granted",
                                             independence="verified"), contracts.PERFORMANCE_ELIGIBLE)
        # The new split: a licence alone supports descriptive research, not performance.
        self.assertEqual(contracts.lifecycle(declared="PERFORMANCE_ELIGIBLE", fetched=True,
                                             quality="pass", permission="granted",
                                             independence="unverified"), contracts.LICENSED_RESEARCH)
        with self.assertRaises(ValueError):
            contracts.lifecycle(declared="DONE", fetched=True, quality="pass",
                                permission="granted", independence="verified")


class CoverageScanTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.root = Path(self.folder.name)

    def tearDown(self):
        self.folder.cleanup()

    def test_independence_requires_a_compared_second_source(self):
        granted = {"status": "granted", "license_or_permission_reference": "operator assertion",
                   "redistribution": False}
        snapshot(self.root, "sh510300", "none", bars(DAILY), consent=granted,
                 declared="LICENSED_RESEARCH")
        rows = coverage.scan(self.root)
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["quality"], "pass")
        self.assertEqual(row["dataset_type"], "ETF_OHLCV")
        self.assertEqual(row["frequency"], "daily")
        self.assertEqual(row["independence"], "unverified")
        self.assertEqual(row["gap_days"], 0)
        # A granted licence alone reaches licensed research; a second source is what unlocks performance.
        self.assertEqual(row["lifecycle"], contracts.LICENSED_RESEARCH)
        self.assertEqual(coverage.summary(rows)["performance_eligible"], 0)

    def test_venue_published_source_is_not_independence_by_itself(self):
        granted = {"status": "granted", "license_or_permission_reference": "operator assertion",
                   "redistribution": False}
        snapshot(self.root, "cffex-daily", None, [{"date": "2026-10-19", "volume": 1.0,
                                                   "openinterest": 2.0}],
                 provider="Official exchange daily statistics (www.cffex.com.cn)", consent=granted)
        row = coverage.scan(self.root)[0]
        self.assertEqual(row["independence"], "unverified")
        self.assertIsNone(row["cross_verification"])

    def test_edited_or_inconsistent_snapshot_is_a_failure_not_coverage(self):
        directory = snapshot(self.root, "sh510300", "none", bars(DAILY))
        (directory / "raw.json").write_bytes(b"tampered\n")
        row = coverage.scan(self.root)[0]
        self.assertEqual(row["quality"], "fail")
        self.assertTrue(any("hash mismatch" in finding for finding in row["quality_findings"]))
        self.assertEqual(row["lifecycle"], contracts.DISCOVERED)
        self.assertEqual(coverage.summary([row])["verified"], 0)

    def test_manifest_metadata_must_agree_with_the_bytes(self):
        directory = snapshot(self.root, "sh510300", "none", bars(DAILY))
        manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
        manifest["rows"] = 3
        (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        self.assertEqual(coverage.scan(self.root)[0]["quality"], "fail")

    def test_corporate_action_directories_are_not_scanned_as_price_series(self):
        snapshot(self.root, "sh510300", "none", bars(DAILY))
        issuer = self.root / "sh510300" / "issuer" / "2019-01-10"
        issuer.mkdir(parents=True)
        (issuer / "manifest.json").write_text(json.dumps({"pdf_sha256": "x"}), encoding="utf-8")
        self.assertEqual(len(coverage.scan(self.root)), 1)


class DataV2ArtefactTests(unittest.TestCase):
    """The generators read whatever data/ currently holds, so only their invariants are pinned here."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        output = patch("marketlab.data_v2.RUNS", Path(directory.name))
        output.start()
        self.addCleanup(output.stop)

    def test_crosscheck_never_merges_and_never_claims_independence(self):
        from marketlab import data_v2
        payload = data_v2.build_crosscheck()
        for comparison in payload["comparisons"]:
            self.assertFalse(comparison["prices_merged"])
            self.assertFalse(comparison["independent_block_available"])
            self.assertIn("not independent", comparison["independence"])
        self.assertTrue(payload["missing_for_independent_block"])

    def test_corporate_action_ledger_stays_explicit_and_unprocessed(self):
        from marketlab import data_v2
        payload = data_v2.build_corporate_actions()
        self.assertTrue(payload["ledger_cash_events"])
        for event in payload["ledger_cash_events"]:
            self.assertIn(event["status"], {"synthetic", "needs_issuer_evidence"})
            self.assertEqual(len(event["event_sha256"]), 64)
            self.assertLess(event["registration_date"], event["ex_date"])
        self.assertIn("尚未", payload["run_state"])

    def test_rejected_series_are_never_silently_filled(self):
        from marketlab import data_v2
        payload = data_v2.build_anomalies()
        for entry in payload["series"]:
            if "handling" in entry:
                self.assertIn("拒绝导入", entry["handling"])

    def test_lifecycle_artefact_lists_only_states_the_evidence_supports(self):
        from marketlab import data_v2
        payload = data_v2._lifecycle(data_v2.build_contracts())
        for state in payload["by_dataset_type"]:
            for reached in state["lifecycle"]:
                self.assertIn(reached, contracts.LIFECYCLE_RANK)
                if state["lifecycle_evidence"]["independence"] == ["unverified"]:
                    self.assertNotEqual(reached, contracts.CROSS_VERIFIED)


class RealArchiveLifecycleTests(unittest.TestCase):
    """One check against the archive actually on disk; skipped when the workspace has no data/."""

    def test_real_snapshots_are_not_performance_eligible_without_cross_verification(self):
        if not Path("data").is_dir():
            self.skipTest("no data/ directory in this working directory")
        rows = coverage.scan("data")
        self.assertTrue(rows)
        self.assertEqual([row["path"] for row in rows if row["quality"] != "pass"], [])
        self.assertTrue(all(row["lifecycle"] != contracts.PERFORMANCE_ELIGIBLE for row in rows))
        self.assertEqual(coverage.summary(rows)["performance_eligible"], 0)


if __name__ == "__main__":
    unittest.main()
