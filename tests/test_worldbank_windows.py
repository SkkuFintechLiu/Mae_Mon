"""Synthetic World Bank replies only; all files live in TemporaryDirectory."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from marketlab.macro_source import parse_worldbank
from marketlab.sources_ext import WORLDBANK_PROVIDER, fetch_worldbank_facts


def payload(rows, **metadata):
    return json.dumps([{"page": 1, "pages": 1, "total": len(rows), **metadata},
                       [{"date": str(year), "value": value} for year, value in rows]]).encode()


class Response:
    def __init__(self, raw):
        self.raw = raw

    def read(self, _limit):
        return self.raw

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


class WorldBankWindowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.output = self.root / "snapshot"
        self.consent = self.root / "consent.json"
        self.grant = {
            "schema_version": 1, "status": "granted", "provider": WORLDBANK_PROVIDER,
            "symbols": ["wbUSA.TEST.VALUE"], "data_start": "1960-01-01", "data_end": "2020-12-31",
            "local_raw_storage": True, "derived_historical_use": True, "redistribution": False,
            "permitted_purposes": ["local_historical_research"], "external_model_processing": False,
            "retention_until": "9999-12-31", "license_or_permission_reference": "synthetic-only:no-real-rights",
        }
        self.consent.write_text(json.dumps(self.grant))

    def fetch(self, **kwargs):
        return fetch_worldbank_facts("TEST.VALUE", "USA", self.output,
                                     consent_path=self.consent, **kwargs)

    def test_request_is_year_bounded_and_raw_bytes_are_preserved(self):
        raw = payload([(2002, 3), (2000, 1), (2001, 2)])
        with patch("marketlab.sources_ext.urlopen", return_value=Response(raw)) as network:
            manifest = self.fetch(start="2000-01-01", end="2002-12-31")
        url = network.call_args.args[0].full_url
        self.assertEqual(parse_qs(urlsplit(url).query)["date"], ["2000:2002"])
        self.assertEqual(manifest["sources"][0]["url"], url)
        self.assertEqual((self.output / "worldbank-payload.json").read_bytes(), raw)
        self.assertEqual(manifest["sources"][0]["sha256"], hashlib.sha256(raw).hexdigest())
        bars = (self.output / "bars.json").read_bytes()
        self.assertEqual(manifest["bars_sha256"], hashlib.sha256(bars).hexdigest())
        self.assertEqual([r["date"] for r in json.loads(bars)], ["2000-01-01", "2001-01-01", "2002-01-01"])
        self.assertEqual(manifest["requested_window"], {"start": "2000-01-01", "end": "2002-12-31"})
        self.assertEqual(manifest["returned_window"], {"start": "2000-01-01", "end": "2002-01-01"})
        self.assertEqual(manifest["accepted_window"], manifest["returned_window"])
        self.assertEqual(json.loads((self.output / "manifest.json").read_text()), manifest)

    def test_annual_period_is_never_a_release_or_vintage_timestamp(self):
        with patch("marketlab.sources_ext.urlopen", return_value=Response(payload([(2000, 1), (2002, 3)]))):
            manifest = self.fetch(start="2000-01-01", end="2002-01-01")
        self.assertEqual(manifest["frequency"], "annual")
        temporal = manifest["temporal_metadata"]
        self.assertEqual(temporal, {
            "observation_date_role": "period_start", "observation_period_start": "2000-01-01",
            "observation_period_end": "2002-12-31", "release_timestamp": "unknown",
            "release_timezone": "unknown", "historical_version_date": "unknown",
            "retrieved_at": manifest["retrieved_at"],
        })
        self.assertIn("not release", manifest["observation_period_note"])
        self.assertIn("completeness not verified", manifest["window_validation"])

    def test_null_years_belong_to_returned_not_accepted_window(self):
        raw = payload([(2003, None), (2002, 3), (2001, 2), (2000, None)])
        with patch("marketlab.sources_ext.urlopen", return_value=Response(raw)):
            manifest = self.fetch(start="2000-01-01", end="2003-01-01")
        self.assertEqual(manifest["returned_window"], {"start": "2000-01-01", "end": "2003-01-01"})
        self.assertEqual(manifest["accepted_window"], {"start": "2001-01-01", "end": "2002-01-01"})
        self.assertEqual(manifest["rows"], 2)
        self.assertEqual(manifest["sources"][0]["rows"], 4)
        self.assertEqual(manifest["temporal_metadata"]["observation_period_start"], "2001-01-01")

    def test_out_of_window_response_including_null_years_is_rejected_before_writes(self):
        for outlier in [(1999, 0), (2003, 4), (1999, None), (2003, None)]:
            with self.subTest(outlier=outlier):
                raw = payload([(2000, 1), (2002, 3), outlier])
                with patch("marketlab.sources_ext.urlopen", return_value=Response(raw)):
                    with self.assertRaisesRegex(ValueError, "exceed the requested window"):
                        self.fetch(start="2000-01-01", end="2002-12-31")
                self.assertFalse(self.output.exists())

    def test_midyear_start_does_not_silently_accept_the_whole_year(self):
        with patch("marketlab.sources_ext.urlopen", return_value=Response(payload([(2000, 1)]))):
            with self.assertRaisesRegex(ValueError, "exceed the requested window"):
                self.fetch(start="2000-06-01", end="2000-12-31")
        self.assertFalse(self.output.exists())

    def test_three_positional_arguments_keep_the_legacy_default_window(self):
        with patch("marketlab.sources_ext.urlopen", return_value=Response(payload([(1960, 1), (2020, 2)]))) as network:
            manifest = self.fetch()
        self.assertEqual(parse_qs(urlsplit(network.call_args.args[0].full_url).query)["date"], ["1960:2020"])
        self.assertEqual(manifest["requested_start"], "1960-01-01")
        self.assertEqual(manifest["requested_end"], "2020-01-01")

    def test_invalid_request_dates_and_scope_fail_before_http_or_directory(self):
        for start, end in [("2001-01-01", "2000-01-01"), ("20000101", "2002-01-01"),
                           ("2000-02-30", "2002-01-01"), ("1959-01-01", "2002-01-01"),
                           ("2000-01-01", "2021-01-01")]:
            with self.subTest(start=start, end=end), patch("marketlab.sources_ext.urlopen") as network:
                with self.assertRaises(ValueError):
                    self.fetch(start=start, end=end)
                network.assert_not_called()
                self.assertFalse(self.output.exists())

    def test_consent_denial_precedes_http_and_output(self):
        self.consent.write_text(json.dumps({**self.grant, "status": "pending"}))
        with patch("marketlab.sources_ext.urlopen") as network:
            with self.assertRaisesRegex(ValueError, "pending/deny"):
                self.fetch()
        network.assert_not_called()
        self.assertFalse(self.output.exists())

    def test_partial_pagination_and_metadata_count_mismatch_are_rejected(self):
        for metadata in [{"pages": 2}, {"page": 2}, {"total": 100}]:
            with self.subTest(metadata=metadata):
                with patch("marketlab.sources_ext.urlopen", return_value=Response(payload([(2000, 1)], **metadata))):
                    with self.assertRaises(ValueError):
                        self.fetch(start="2000-01-01", end="2002-01-01")
                self.assertFalse(self.output.exists())

    def test_empty_or_unpublished_response_does_not_create_snapshot(self):
        for raw in [payload([]), payload([(2000, None)]), b'[{"message":"error"}]', b'not json']:
            with self.subTest(raw=raw), patch("marketlab.sources_ext.urlopen", return_value=Response(raw)):
                with self.assertRaises(ValueError):
                    self.fetch(start="2000-01-01", end="2002-01-01")
                self.assertFalse(self.output.exists())

    def test_existing_snapshot_is_untouched_and_not_refetched(self):
        self.output.mkdir()
        original = b'{"old":"evidence"}'
        (self.output / "manifest.json").write_bytes(original)
        with patch("marketlab.sources_ext.urlopen") as network:
            with self.assertRaises(FileExistsError):
                self.fetch()
        network.assert_not_called()
        self.assertEqual((self.output / "manifest.json").read_bytes(), original)
        self.assertEqual(list(self.output.iterdir()), [self.output / "manifest.json"])

    def test_parser_keeps_legacy_shape_sorting_and_equal_duplicates(self):
        raw = payload([(2002, 3), (2000, 1), (2001, None), (2000, 1)])
        self.assertEqual(parse_worldbank(raw), [{"date": "2000-01-01", "value": 1.0},
                                               {"date": "2002-01-01", "value": 3.0}])
        with self.assertRaisesRegex(ValueError, "conflicting duplicate"):
            parse_worldbank(payload([(2000, 1), (2000, 2)]))

    def test_invalid_years_and_nonfinite_values_are_rejected(self):
        for row in [("0000", 1), ("２０００", 1), ("200Q", 1), (2000, True),
                    (2000, "1"), (2000, float("nan")), (2000, float("inf")),
                    (2000, 10 ** 400)]:
            with self.subTest(row=row), patch("marketlab.sources_ext.urlopen", return_value=Response(payload([row]))):
                with self.assertRaises(ValueError):
                    self.fetch(start="2000-01-01", end="2002-01-01")
                self.assertFalse(self.output.exists())


if __name__ == "__main__":
    unittest.main()
