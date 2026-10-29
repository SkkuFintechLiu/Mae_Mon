import copy
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from marketlab import cli, contracts, coverage, fred_source
from tests.test_fred_source import CONSENT, PAYLOAD, Response


GDP = {"symbol": "fred.GDPC1", "series_id": "GDPC1", "dataset_type": "MACRO_OBSERVATION",
       "adapter": "fred.series.observations.v1", "first_date": "2025-01-01",
       "last_date": "2026-04-01", "realtime_start": "2026-07-30", "realtime_end": "2026-07-30",
       "retrieved_at": "2026-10-20T00:00:00+00:00"}
WB = {"symbol": "wbCHN.NY.GDP.MKTP.CD", "dataset_type": "MACRO_OBSERVATION",
      "adapter": "api.worldbank.org.v2.indicator", "first_date": "2000-01-01",
      "last_date": "2020-01-01", "retrieved_at": "2026-10-20T00:00:00+00:00"}


class MacroMetadataTests(unittest.TestCase):
    def test_quarterly_and_annual_legacy_views_do_not_modify_evidence(self):
        for manifest, frequency, end in ((GDP, "quarterly", "2026-06-30"),
                                          (WB, "annual", "2020-12-31")):
            original = copy.deepcopy(manifest)
            self.assertEqual(contracts.frequency_of(manifest), frequency)
            self.assertEqual(contracts.declared_of(manifest)["frequency"], frequency)
            temporal = contracts.temporal_metadata(manifest)
            self.assertEqual(temporal["observation_period_end"], end)
            self.assertEqual(temporal["release_timestamp"], "unknown")
            self.assertEqual(temporal["release_timezone"], "unknown")
            self.assertEqual(temporal["retrieved_at"], manifest["retrieved_at"])
            self.assertEqual(manifest, original)
        self.assertEqual(contracts.temporal_metadata(GDP)["historical_version_date"], "2026-07-30")
        self.assertEqual(contracts.temporal_metadata(WB)["historical_version_date"], "unknown")

    def test_frequency_is_series_metadata_not_a_macro_type_default(self):
        self.assertEqual(contracts.FREQUENCY["MACRO_OBSERVATION"], "unknown")
        self.assertEqual(contracts.frequency_of({"dataset_type": "MACRO_OBSERVATION"}), "unknown")
        for frequency in ("daily", "weekly", "monthly", "quarterly", "annual", "unknown"):
            self.assertEqual(contracts.frequency_of({"frequency": frequency}), frequency)
        for frequency in ("annualized", "event", None, [], 4):
            with self.subTest(frequency=frequency), self.assertRaises(ValueError):
                contracts.frequency_of({"frequency": frequency})
        for manifest, wrong in ((GDP, "annual"), (WB, "quarterly")):
            with self.assertRaisesRegex(ValueError, "conflicts"):
                contracts.frequency_of(dict(manifest, frequency=wrong))

    def test_period_boundaries_and_unknown_publication_remain_separate(self):
        for frequency, first, end in (("daily", "2020-02-01", "2020-02-01"),
                                       ("weekly", "2020-02-01", "2020-02-07"),
                                       ("monthly", "2020-02-01", "2020-02-29"),
                                       ("quarterly", "2020-01-01", "2020-03-31"),
                                       ("annual", "2020-01-01", "2020-12-31"),
                                       ("unknown", "2020-01-01", "unknown")):
            temporal = contracts.temporal_metadata({"frequency": frequency, "first_date": first,
                "last_date": first, "temporal_metadata": {"observation_date_role": "period_start"}})
            self.assertEqual(temporal["observation_period_start"], first)
            self.assertEqual(temporal["observation_period_end"], end)
            self.assertEqual(temporal["release_timestamp"], "unknown")
        with self.assertRaisesRegex(ValueError, "period start"):
            contracts.temporal_metadata(dict(GDP, last_date="2026-05-01"))
        with self.assertRaisesRegex(ValueError, "timezone"):
            contracts.temporal_metadata(dict(GDP, temporal_metadata={"release_timestamp": "2026-04-30"}))
        for conflicting in ({"observation_period_end": "2026-12-31"},
                            {"historical_version_date": "2026-10-20"},
                            {"retrieved_at": "2026-04-30T08:30:00-04:00"}):
            with self.assertRaisesRegex(ValueError, "conflicts with snapshot"):
                contracts.temporal_metadata(dict(GDP, temporal_metadata=conflicting))

    def test_coverage_uses_legacy_series_view_and_never_writes_its_manifest(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            raw = b"original response"
            body = json.dumps([{"date": "2025-01-01", "value": 1},
                               {"date": "2026-04-01", "value": 2}]).encode()
            manifest = dict(GDP, provider=fred_source.PROVIDER, rows=2,
                bars_sha256=hashlib.sha256(body).hexdigest(),
                sources=[{"file": "raw.json", "sha256": hashlib.sha256(raw).hexdigest()}],
                declared_lifecycle="DISCOVERED")
            (root / "raw.json").write_bytes(raw)
            (root / "bars.json").write_bytes(body)
            path = root / "manifest.json"
            path.write_text(json.dumps(manifest), encoding="utf-8")
            original = path.read_bytes()
            result = coverage.describe(root)
            self.assertEqual(result["quality"], "pass")
            self.assertEqual(result["frequency"], "quarterly")
            self.assertEqual(result["temporal_metadata"]["release_timestamp"], "unknown")
            self.assertEqual(path.read_bytes(), original)
            manifest["frequency"] = "annual"
            path.write_text(json.dumps(manifest), encoding="utf-8")
            self.assertEqual(coverage.describe(root)["quality"], "fail")

    def test_new_fred_snapshot_has_explicit_quarterly_metadata_without_new_api(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            consent = root / "consent.json"
            consent.write_text(json.dumps(dict(CONSENT, symbols=["fred.GDPC1"])), encoding="utf-8")
            with mock.patch.object(fred_source, "urlopen", return_value=Response(PAYLOAD)) as opened:
                result = fred_source.fetch_series("GDPC1", "2010-01-01", "2010-12-31", root / "out",
                    api_key="fixture-only", realtime_start="2012-01-01", consent_path=consent)
            self.assertEqual(opened.call_count, 1)
            self.assertEqual(result["frequency"], "quarterly")
            temporal = result["temporal_metadata"]
            self.assertEqual(temporal["observation_period_end"], "2010-06-30")
            self.assertEqual(temporal["historical_version_date"], "2012-01-01")
            self.assertEqual(temporal["release_timestamp"], "unknown")
            self.assertEqual(temporal["retrieved_at"], result["retrieved_at"])
            self.assertEqual((root / "out" / "fred-payload.json").read_bytes(), PAYLOAD)
            self.assertNotIn("fixture-only", json.dumps(result))
            invalid = PAYLOAD.replace(b"2010-04-01", b"2010-05-01")
            with mock.patch.object(fred_source, "urlopen", return_value=Response(invalid)):
                with self.assertRaisesRegex(ValueError, "period start"):
                    fred_source.fetch_series("GDPC1", "2010-01-01", "2010-12-31", root / "bad",
                        api_key="fixture-only", consent_path=consent)
            self.assertFalse((root / "bad").exists())

    def test_worldbank_cli_forwards_the_requested_window(self):
        with tempfile.TemporaryDirectory() as directory:
            with mock.patch("sys.argv", ["marketlab", "fetch", "--source", "worldbank", "--symbol",
                    "CHN.NY.GDP.MKTP.CD", "--start", "2000-01-01", "--end", "2020-12-31",
                    "--output", str(Path(directory) / "out"), "--consent", "fixture-consent.json"]), \
                 mock.patch("marketlab.sources_ext.fetch_worldbank_facts", return_value={}) as fetched, \
                 mock.patch("builtins.print"):
                cli.main()
            self.assertEqual(fetched.call_args.kwargs["start"], "2000-01-01")
            self.assertEqual(fetched.call_args.kwargs["end"], "2020-12-31")
            self.assertEqual(fetched.call_args.kwargs["consent_path"], "fixture-consent.json")


if __name__ == "__main__":
    unittest.main()
