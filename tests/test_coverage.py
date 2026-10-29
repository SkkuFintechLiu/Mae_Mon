"""Coverage matrix and benchmark import are verified against bytes, not declarations."""
import csv
import json
import tempfile
import unittest
from pathlib import Path

from marketlab.archive_source import import_benchmark
from marketlab.coverage import scan, summary

CONSENT = {
    "schema_version": 1, "status": "granted",
    "provider": "Local A-share archive (AKShare wrappers over Sina/Tencent)",
    "license_or_permission_reference": "unit-test fixture, not a real permission",
    "symbols": ["idxCSI300沪深300"], "data_start": "2005-01-01", "data_end": "2020-12-31",
    "local_raw_storage": True, "derived_historical_use": True, "redistribution": False,
    "permitted_purposes": ["local_historical_research"],
    "external_model_processing": False, "retention_until": "2099-12-31",
}
CSV = "Date,Open,High,Low,Close,Volume\n2005-01-04,1.0,1.1,0.9,1.05,100\n2005-01-05,1.05,1.2,1.0,1.1,120\n"
NAME = "CSI300沪深300"


def archive(root: Path, rows: int = 2, body: str = CSV) -> Path:
    (root / "global_benchmark").mkdir(parents=True, exist_ok=True)
    (root / "market_data_audit").mkdir(parents=True, exist_ok=True)
    (root / "global_benchmark" / f"{NAME}.csv").write_text(body, encoding="utf-8")
    with (root / "market_data_audit" / "manifest_global_benchmark_2005_2025.csv").open(
            "w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(["name", "rows"])
        writer.writerow([NAME, rows])
    return root


class BenchmarkImportTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.root = Path(self.folder.name)
        self.consent = self.root / "consent.json"
        self.consent.write_text(json.dumps(CONSENT), encoding="utf-8")

    def tearDown(self):
        self.folder.cleanup()

    def test_imports_declared_benchmark_and_scans_clean(self):
        source = archive(self.root / "arc")
        manifest = import_benchmark(NAME, source, self.root / "snap", consent_path=self.consent)
        self.assertEqual(manifest["symbol"], f"idx{NAME}")
        self.assertEqual(manifest["rows"], 2)
        self.assertEqual(manifest["adjustment"], "not_applicable")
        rows = scan(self.root / "snap")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["quality"], "pass")
        self.assertEqual(summary(rows)["verified"], 1)

    def test_edited_benchmark_is_refused_and_reported_as_failure(self):
        source = archive(self.root / "arc")
        import_benchmark(NAME, source, self.root / "snap", consent_path=self.consent)
        target = self.root / "snap" / f"archive-{NAME}.csv"
        target.write_text(CSV.replace("1.05", "1.06"), encoding="utf-8")
        rows = scan(self.root / "snap")
        self.assertEqual(rows[0]["quality"], "fail")
        self.assertIn("hash mismatch", " ".join(rows[0]["quality_findings"]))

    def test_declared_row_count_mismatch_and_unknown_names_fail_closed(self):
        bad = archive(self.root / "arc", rows=99)
        with self.assertRaises(ValueError):
            import_benchmark(NAME, bad, self.root / "s1", consent_path=self.consent)
        with self.assertRaises(ValueError):
            import_benchmark("不存在", bad, self.root / "s2", consent_path=self.consent)
        with self.assertRaises(ValueError):
            import_benchmark("../escape", bad, self.root / "s3", consent_path=self.consent)
        self.assertFalse((self.root / "s1").exists())
        self.assertFalse((self.root / "s3").exists())

    def test_consent_must_cover_the_symbol_and_window(self):
        source = archive(self.root / "arc")
        other = dict(CONSENT, symbols=["idxOTHER"])
        path = self.root / "other.json"
        path.write_text(json.dumps(other), encoding="utf-8")
        with self.assertRaises(ValueError):
            import_benchmark(NAME, source, self.root / "snap", consent_path=path)
        self.assertFalse((self.root / "snap").exists())


class CoverageScanTests(unittest.TestCase):
    def test_missing_manifest_and_bars_fail_closed(self):
        with tempfile.TemporaryDirectory() as folder:
            empty = Path(folder) / "empty"
            empty.mkdir()
            (empty / "manifest.json").write_text("{}", encoding="utf-8")
            rows = scan(folder)
            self.assertTrue(rows)
            self.assertTrue(all(row["quality"] == "fail" for row in rows))

    def test_calendar_and_action_manifests_are_not_scanned_as_price_series(self):
        with tempfile.TemporaryDirectory() as folder:
            for kind in ("calendar", "actions", "issuer"):
                directory = Path(folder) / "data" / "exchange" / kind / "shfe-2026"
                directory.mkdir(parents=True)
                (directory / "manifest.json").write_text("{}", encoding="utf-8")
            self.assertEqual(scan(folder), [])

    def test_summary_counts_only_verified_snapshots(self):
        rows = [{"quality": "pass", "rows": 5, "provider": "p", "lifecycle": "QUALITY_CHECKED",
                 "dataset_type": "ETF_OHLCV"},
                {"quality": "fail", "rows": 0, "provider": None, "lifecycle": "DISCOVERED",
                 "dataset_type": None}]
        self.assertEqual(summary(rows), {"snapshots": 2, "verified": 1, "failed": 1,
                                         "rows_total": 5, "lifecycle": {"QUALITY_CHECKED": 1,
                                                                        "DISCOVERED": 1},
                                         "performance_eligible": 0,
                                         "licensed_research": 0, "dataset_types": ["ETF_OHLCV"],
                                         "providers": ["p"]})


if __name__ == "__main__":
    unittest.main()
