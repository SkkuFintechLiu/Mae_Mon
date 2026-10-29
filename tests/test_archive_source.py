"""Importing a third-party stock archive stays byte-exact, permitted, and refused when edited."""
import csv
import io
import json
import tempfile
import unittest
from pathlib import Path

from marketlab.archive_source import ARCHIVE_PROVIDER, import_archive
from marketlab.data import load_snapshot

ROWS = [["2005-01-04", "1.83", "1.84", "1.80", "1.81", "1141460.0"],
        ["2005-01-05", "1.80", "1.82", "1.77", "1.78", "3923792.0"]]
HEADER = ["Date", "Open", "High", "Low", "Close", "Volume"]
MANIFEST = ["code", "source", "category", "adjust", "start_date", "end_date", "rows"]


def archive(root, rows=None, declared=None):
    data = Path(root) / "ashare_full_data"
    data.mkdir(parents=True)
    body = io.StringIO()
    csv.writer(body, lineterminator="\n").writerows([HEADER] + (rows or ROWS))
    (data / "000027.csv").write_text(body.getvalue(), encoding="utf-8")
    record = declared or {"code": "000027", "source": "akshare.stock_zh_a_daily(sina)", "category": "listed",
                          "adjust": "qfq", "start_date": "2005-01-04", "end_date": "2005-01-05", "rows": "2"}
    manifest = io.StringIO()
    writer = csv.DictWriter(manifest, fieldnames=MANIFEST, lineterminator="\n")
    writer.writeheader()
    writer.writerow(record)
    (Path(root) / "manifest_ashare_500_2005_2025.csv").write_text(manifest.getvalue(), encoding="utf-8")
    return root


def consent(root, **overrides):
    document = {"schema_version": 1, "status": "granted", "provider": ARCHIVE_PROVIDER,
                "license_or_permission_reference": "operator asserted: locally collected archive",
                "symbols": ["ash000027"], "data_start": "2005-01-01", "data_end": "2005-12-31",
                "local_raw_storage": True, "derived_historical_use": True, "redistribution": False,
                "permitted_purposes": ["local_historical_research"], "external_model_processing": False,
                "retention_until": "2099-12-31"}
    document.update(overrides)
    path = Path(root) / "consent.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


class ArchiveImportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.source = archive(self.root / "archive")
        self.consent = consent(self.root)

    def tearDown(self):
        self.temp.cleanup()

    def test_import_copies_raw_bytes_and_records_both_hashes(self):
        output = self.root / "snap"
        manifest = import_archive("000027", self.source, output, consent_path=self.consent)
        self.assertEqual(manifest["provider"], ARCHIVE_PROVIDER)
        self.assertEqual((manifest["rows"], manifest["adjustment"], manifest["symbol"]), (2, "qfq", "ash000027"))
        self.assertEqual((output / "archive-000027.csv").read_bytes(),
                         (self.source / "ashare_full_data" / "000027.csv").read_bytes())
        bars, loaded = load_snapshot(output, consent_path=self.consent)
        self.assertEqual([bar["close"] for bar in bars], [1.81, 1.78])
        self.assertEqual(loaded["bars_sha256"], manifest["bars_sha256"])

    def test_edited_archive_file_is_refused_on_load(self):
        output = self.root / "snap"
        import_archive("000027", self.source, output, consent_path=self.consent)
        (output / "archive-000027.csv").write_text("tampered", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "raw source hash mismatch"):
            load_snapshot(output, consent_path=self.consent)

    def test_pending_consent_and_wrong_scope_block_the_import(self):
        pending = self.root / "pending.json"
        pending.write_text(json.dumps({"schema_version": 1, "status": "pending"}), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "not granted"):
            import_archive("000027", self.source, self.root / "a", consent_path=pending)
        with self.assertRaisesRegex(ValueError, "outside data access consent"):
            import_archive("000027", self.source, self.root / "b", consent_path=consent(self.root, symbols=["ash000001"]))
        for name in ("a", "b"):
            self.assertFalse((self.root / name).exists())

    def test_archive_disagreements_and_bad_rows_fail_closed(self):
        cases = [
            ({"adjust": "hfq"}, ROWS),
            ({"source": "unknown"}, ROWS),
            ({"rows": "3"}, ROWS),
            ({"end_date": "2005-01-06"}, ROWS),
            ({}, [ROWS[0], ["2005-01-05", "x", "1.82", "1.77", "1.78", "1"]]),
            ({}, [ROWS[1], ROWS[0]]),
            ({}, [[*ROWS[0][:4], "0", "1"]]),
        ]
        for index, (declared, rows) in enumerate(cases):
            source = archive(self.root / f"bad{index}", rows=rows,
                             declared=({"code": "000027", "source": "akshare.stock_zh_a_daily(sina)",
                                        "category": "listed", "adjust": "qfq", "start_date": "2005-01-04",
                                        "end_date": "2005-01-05", "rows": "2"} | declared))
            with self.subTest(case=index), self.assertRaises(ValueError):
                import_archive("000027", source, self.root / f"out{index}", consent_path=self.consent)
        with self.assertRaisesRegex(ValueError, "six-digit"):
            import_archive("00027", self.source, self.root / "c", consent_path=self.consent)
        with self.assertRaisesRegex(ValueError, "does not declare"):
            import_archive("000028", self.source, self.root / "d", consent_path=self.consent)

    def test_manifest_must_be_pinned_and_unique_per_code(self):
        self.source.joinpath("manifest_ashare_500_2005_2025.csv").rename(
            self.source / "manifest_extra.csv")
        with self.assertRaisesRegex(ValueError, "exactly one manifest"):
            import_archive("000027", self.source, self.root / "e", consent_path=self.consent)


if __name__ == "__main__":
    unittest.main()
