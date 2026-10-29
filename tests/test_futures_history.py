import json
import tempfile
import unittest
from pathlib import Path

from marketlab import futures_history


def write_day(root: Path, day: str, rows: list[dict]) -> None:
    directory = root / day
    directory.mkdir(parents=True)
    body = json.dumps(rows, ensure_ascii=False, sort_keys=True, indent=1).encode()
    (directory / "bars.json").write_bytes(body)
    (directory / "raw.json").write_bytes(b"{}")
    manifest = {"symbol": "shfe-daily", "provider": "p", "dataset_type": "FUTURES_SETTLEMENT_DAY",
                "venue": "shfe", "first_date": day, "last_date": day, "rows": len(rows),
                "traded_rows": len(rows), "bars_sha256": __import__("hashlib").sha256(body).hexdigest(),
                "sources": [{"file": "raw.json",
                             "sha256": __import__("hashlib").sha256(b"{}").hexdigest()}]}
    (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")


def row(contract: str, product: str, day: str, traded: bool = True) -> dict:
    return {"date": day, "contract": contract, "product": product, "traded": traded,
            "volume": 10.0, "openinterest": 5.0}


class FuturesCoverageTests(unittest.TestCase):
    def test_counts_sessions_per_contract_from_verified_days(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            write_day(root, "2020-01-02", [row("cu2001", "cu", "2020-01-02"),
                                           row("rb2005", "rb", "2020-01-02", traded=False)])
            write_day(root, "2020-01-03", [row("cu2001", "cu", "2020-01-03")])
            result = futures_history.coverage(root)
        self.assertEqual(result["day_archives"], 2)
        self.assertEqual(result["contracts"], 2)
        self.assertEqual(result["contracts_at_min_sessions"], 2)
        cu = next(item for item in result["longest_lived"] if item["contract"] == "cu2001")
        self.assertEqual((cu["sessions"], cu["first"], cu["last"]), (2, "2020-01-02", "2020-01-03"))
        rb = next(item for item in result["longest_lived"] if item["contract"] == "rb2005")
        self.assertEqual(rb["traded_sessions"], 0)
        self.assertEqual(result["window"], ["2020-01-02", "2020-01-03"])

    def test_min_sessions_filters_short_lived_contracts(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            write_day(root, "2020-01-02", [row("cu2001", "cu", "2020-01-02")])
            write_day(root, "2020-01-03", [row("cu2001", "cu", "2020-01-03"),
                                           row("cu2012", "cu", "2020-01-03")])
            result = futures_history.coverage(root, min_sessions=2)
        self.assertEqual(result["contracts"], 2)
        self.assertEqual(result["contracts_at_min_sessions"], 1)

    def test_an_edited_day_is_reported_never_counted(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            write_day(root, "2020-01-02", [row("cu2001", "cu", "2020-01-02")])
            write_day(root, "2020-01-03", [row("cu2001", "cu", "2020-01-03")])
            (root / "2020-01-03" / "bars.json").write_text("[]", encoding="utf-8")
            result = futures_history.coverage(root)
        self.assertEqual(result["day_archives"], 1)
        self.assertEqual(result["contracts"], 1)
        self.assertEqual(len(result["verification_failed"]), 1)
        self.assertIn("hash mismatch", result["verification_failed"][0]["failure"])

    def test_no_archives_fails_closed(self):
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaises(ValueError):
                futures_history.coverage(Path(temp))


if __name__ == "__main__":
    unittest.main()
