"""Offline checks for the AKShare adapter; the collector itself is not exercised here."""
import hashlib
import json
from pathlib import Path
import tempfile
import types
import unittest
from unittest.mock import patch

from marketlab import sources
from marketlab.akshare_source import COLUMNS, parse_payload, snapshot_rows
from marketlab.data import load_snapshot, read_snapshot_manifest

ROOT = Path(__file__).resolve().parents[1]
DAYS = ["2024-01-02", "2024-01-03", "2024-01-04"]


def record(day, close, volume=1000):
    close = float(close)
    return [day, repr(close), repr(close), repr(close + 0.1), repr(close - 0.1), str(volume),
            "1000.0", "1.0", "1.0", "0.01", "0.5"]


def payload(records, columns=None):
    return json.dumps({"schema_version": 1, "symbol": "sh510300", "year": 2024,
                       "columns": COLUMNS if columns is None else columns,
                       "records": records}).encode()


class Frame:
    """Stands in for the DataFrame fund_etf_hist_em returns."""

    def __init__(self, rows):
        self.rows = rows
        self.columns = COLUMNS

    def __len__(self):
        return len(self.rows)

    def itertuples(self, index=False):
        return iter(self.rows)


class AkshareParseTests(unittest.TestCase):
    def test_parse_maps_recorded_columns_to_bars(self):
        bars = parse_payload(payload([record("2024-01-02", 3.1), record("2024-01-03", 3.2)]))
        self.assertEqual([bar["date"] for bar in bars], ["2024-01-02", "2024-01-03"])
        self.assertEqual(bars[0], {"date": "2024-01-02", "open": 3.1, "close": 3.1,
                                   "high": 3.2, "low": 3.0, "volume": 1000.0})

    def test_parse_rejects_unverified_field_meaning_and_bad_cells(self):
        cases = [
            payload([record("2024-01-02", 3.1)], columns=COLUMNS[:-1]),
            payload([]),
            payload([record("2024-01-02", 3.1), record("2024-01-02", 3.2)]),
            payload([record("20240102", 3.1)]),
            payload([["2024-01-02", " 3.1", "3.1", "3.2", "3.0", "1000.0", "1", "1", "1", "0", "0"],
                     ["2024-01-03", "3.2", "3.2", "3.3", "3.1", "1000.0", "1", "1", "1", "0", "0"]]),
            payload([["2024-01-02", "3.1", "3.1", "3.2", "3.0", "", "1", "1", "1", "0", "0"]]),
            b"{not json",
        ]
        for raw in cases:
            with self.subTest(raw=raw[:40]), self.assertRaises(ValueError):
                parse_payload(raw)

    def test_snapshot_rows_verifies_hash_and_metadata(self):
        raw = payload([record(day, 3.1 + i) for i, day in enumerate(DAYS)])
        bars = parse_payload(raw)
        manifest = {"bars_sha256": hashlib.sha256(raw).hexdigest(), "first_date": DAYS[0],
                    "last_date": DAYS[-1], "rows": len(bars),
                    "sources": [{"year": 2024, "file": "2024.json"}]}
        self.assertEqual(snapshot_rows(raw, manifest), bars)
        for change in ({"bars_sha256": "0" * 64}, {"rows": 2}, {"last_date": "2024-01-05"},
                       {"sources": []}, {"sources": [{"year": "24"}]}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                snapshot_rows(raw, {**manifest, **change})


class AkshareGateTests(unittest.TestCase):
    def consent(self, provider):
        return (b"{}", {"status": "granted", "provider": provider, "symbols": ["sh510300"],
                        "data_start": "2024-01-01", "data_end": "2024-12-31"})

    def run_download(self, provider, upstream, fake=None):
        module = types.ModuleType("akshare")
        module.fund_etf_hist_em = fake
        with patch("marketlab.sources.verify_upstream",
                   return_value={"akshare_version": sources.PINNED_VERSION,
                                 "upstream_host": upstream, "module": "fund_etf_em.py",
                                 "function": "fund_etf_hist_em"}), \
                patch("marketlab.sources.read_consent", return_value=self.consent(provider)), \
                patch("marketlab.sources._import_module",
                      side_effect=lambda name: module if name == "akshare" else module), \
                tempfile.TemporaryDirectory() as folder:
            return sources.download("sh510300", "2024-01-01", "2024-12-31", folder)

    def test_consent_must_name_the_verified_upstream_not_the_wrapper(self):
        with self.assertRaisesRegex(ValueError, "outside data access consent"):
            self.run_download("AKShare", sources.PINNED_UPSTREAM)
        called = []
        with patch.object(sources, "parse_payload", return_value=[]):
            with self.assertRaises(ValueError):
                self.run_download(sources.PINNED_UPSTREAM, sources.PINNED_UPSTREAM,
                                  fake=lambda **kwargs: called.append(kwargs) or Frame([]))
        self.assertEqual(len(called), 1)
        self.assertEqual(called[0]["adjust"], "")

    def test_collector_refuses_an_unpinned_or_changed_akshare(self):
        for version, hosts in ((None, sources.PINNED_UPSTREAM), ("1.20.0", sources.PINNED_UPSTREAM),
                               (sources.PINNED_VERSION, "other.example.com")):
            fake_module = types.ModuleType("akshare.fund.fund_etf_em")
            fake_module.fund_etf_hist_em = lambda **kwargs: None
            with self.subTest(version=version, hosts=hosts), \
                    patch("marketlab.sources.importlib.metadata.version",
                          side_effect=importlib_missing() if version is None else (lambda name: version)), \
                    patch("marketlab.sources._import_module", return_value=fake_module), \
                    patch("marketlab.sources.inspect.getsourcefile",
                          return_value="/site-packages/akshare/fund/fund_etf_em.py"), \
                    patch("marketlab.sources.inspect.getsource",
                          return_value=f"url = 'https://{hosts}/api/qt/stock/kline/get'"):
                with self.assertRaises(ValueError):
                    sources.verify_upstream()

    def test_verified_pin_returns_recorded_provenance(self):
        fake_module = types.ModuleType("akshare.fund.fund_etf_em")
        fake_module.fund_etf_hist_em = lambda **kwargs: None
        with patch("marketlab.sources.importlib.metadata.version", return_value=sources.PINNED_VERSION), \
                patch("marketlab.sources._import_module", return_value=fake_module), \
                patch("marketlab.sources.inspect.getsourcefile",
                      return_value="/site-packages/akshare/fund/fund_etf_em.py"), \
                patch("marketlab.sources.inspect.getsource",
                      return_value="url = 'https://push2his.eastmoney.com/api/qt/stock/kline/get'"):
            provenance = sources.verify_upstream()
        self.assertEqual(provenance, {"akshare_version": "1.19.1", "upstream_host": "push2his.eastmoney.com",
                                      "module": "fund_etf_em.py", "function": "fund_etf_hist_em"})


class AkshareSnapshotShapeTests(unittest.TestCase):
    """A recorded snapshot must fail closed when consent is pending, like the Tencent one."""

    def test_akshare_shaped_snapshot_is_not_readable_without_consent(self):
        raw = payload([record(day, 3.1 + i) for i, day in enumerate(DAYS)])
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "bars.json").write_bytes(raw)
            (root / "2024.json").write_bytes(raw)
            (root / "manifest.json").write_text(json.dumps({
                "symbol": "sh510300", "provider": sources.PINNED_UPSTREAM },
                ensure_ascii=False), encoding="utf-8")
            manifest = read_snapshot_manifest(root)
            self.assertEqual(manifest["provider"], sources.PINNED_UPSTREAM)
            with self.assertRaisesRegex(ValueError, "data access consent"):
                load_snapshot(root)
            self.assertFalse((ROOT / "data" / "akshare").exists())


def importlib_missing():
    import importlib.metadata

    def raiser(name):
        raise importlib.metadata.PackageNotFoundError(name)
    return raiser


if __name__ == "__main__":
    unittest.main()
