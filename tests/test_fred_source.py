import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from marketlab import data_authorization, fred_source

CONSENT = {"schema_version": 1, "status": "granted", "provider": fred_source.PROVIDER,
           "symbols": ["fred.DGS10"], "data_start": "2010-01-01", "data_end": "2026-10-19",
           "local_raw_storage": True, "derived_historical_use": True, "redistribution": False,
           "permitted_purposes": ["local_historical_research"],
           "external_model_processing": False, "retention_until": "2027-12-31",
           "license_or_permission_reference": "operator assertion; upstream series rights unverified"}


def write_consent(path: Path) -> None:
    path.write_text(json.dumps(CONSENT), encoding="utf-8")


class Response:
    def __init__(self, body: bytes):
        self._body = body

    def read(self, _limit: int = -1) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False


PAYLOAD = json.dumps({"observations": [
    {"date": "2010-01-01", "value": "1.5", "realtime_start": "2012-01-01", "realtime_end": "2012-01-01"},
    {"date": "2010-04-01", "value": "."}]}).encode()


class FredSourceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.consent = self.root / "consent.json"
        write_consent(self.consent)

    def tearDown(self):
        self.temp.cleanup()

    def test_requires_a_key_before_any_request(self):
        with mock.patch.object(fred_source, "urlopen") as opened:
            with self.assertRaises(fred_source.CredentialRequired):
                fred_source.fetch_series("DGS10", "2010-01-01", "2010-12-31", self.root / "out",
                                         api_key="", consent_path=self.consent)
        self.assertFalse(opened.called)
        self.assertFalse((self.root / "out").exists())

    def test_rejected_key_is_reported_as_credential_required(self):
        from urllib.error import HTTPError
        error = HTTPError("u", 400, "Bad Request", {}, None)
        error.read = lambda _n=None: b'{"error_message":"Variable api_key is not registered"}'
        with mock.patch.object(fred_source, "urlopen", side_effect=error):
            with self.assertRaises(fred_source.CredentialRequired):
                fred_source.fetch_series("DGS10", "2010-01-01", "2010-12-31", self.root / "out",
                                         api_key="fake", consent_path=self.consent)
        self.assertFalse((self.root / "out").exists())

    def test_vintage_request_records_raw_payload_and_never_writes_the_key(self):
        with mock.patch.object(fred_source, "urlopen", return_value=Response(PAYLOAD)) as opened:
            manifest = fred_source.fetch_series("DGS10", "2010-01-01", "2010-12-31",
                                                self.root / "out", api_key="secret-key",
                                                realtime_start="2012-01-01", realtime_end="2012-01-01",
                                                consent_path=self.consent)
        request_arg = opened.call_args.args[0]
        self.assertIn("api_key=secret-key", request_arg.full_url)
        self.assertNotIn("secret-key", json.dumps(manifest))
        self.assertNotIn(b"secret-key", (self.root / "out" / "manifest.json").read_bytes())
        self.assertEqual(manifest["rows"], 2)
        self.assertEqual(manifest["missing_values"], 1)
        self.assertEqual(manifest["dataset_type"], "MACRO_OBSERVATION")
        self.assertEqual(manifest["realtime_start"], "2012-01-01")
        self.assertNotIn("api_key", manifest["sources"][0]["url"])
        bars = json.loads((self.root / "out" / "bars.json").read_text(encoding="utf-8"))
        self.assertEqual([row["value"] for row in bars], [1.5, None])
        self.assertEqual(bars[0]["realtime_start"], "2012-01-01")

    def test_consent_scope_is_enforced_before_the_network(self):
        with mock.patch.object(fred_source, "urlopen") as opened:
            with self.assertRaises(ValueError):
                fred_source.fetch_series("GDPC1", "2010-01-01", "2010-12-31", self.root / "out",
                                         api_key="k", consent_path=self.consent)
        self.assertFalse(opened.called)

    def test_existing_snapshot_is_never_overwritten(self):
        (self.root / "out").mkdir()
        (self.root / "out" / "manifest.json").write_text("{}", encoding="utf-8")
        with mock.patch.object(fred_source, "urlopen", return_value=Response(PAYLOAD)):
            with self.assertRaises(FileExistsError):
                fred_source.fetch_series("DGS10", "2010-01-01", "2010-12-31", self.root / "out",
                                         api_key="k", consent_path=self.consent)

    def test_series_url_omits_the_key_and_rejects_bad_ids(self):
        url = fred_source.series_url("DGS10", "2018-01-01", "2025-12-31")
        self.assertNotIn("api_key", url)
        self.assertIn("output_type=1", url)
        with self.assertRaises(ValueError):
            fred_source.series_url("dgs10", "2018-01-01", "2025-12-31")

    def test_parse_rejects_non_monotonic_and_non_numeric(self):
        with self.assertRaises(ValueError):
            fred_source.parse_observations(json.dumps({"observations": [
                {"date": "2010-04-01", "value": "1"}, {"date": "2010-01-01", "value": "2"}]}).encode())
        with self.assertRaises(ValueError):
            fred_source.parse_observations(json.dumps({"observations": [
                {"date": "2010-01-01", "value": "abc"}]}).encode())
        with self.assertRaises(ValueError):
            fred_source.parse_observations(b"not json")

    def test_pending_consent_blocks_the_request(self):
        pending = dict(CONSENT, status="pending", permitted_purposes=[],
                       local_raw_storage=False, derived_historical_use=False)
        (self.root / "pending.json").write_text(json.dumps(pending), encoding="utf-8")
        with mock.patch.object(fred_source, "urlopen") as opened:
            with self.assertRaises(ValueError):
                fred_source.fetch_series("DGS10", "2010-01-01", "2010-12-31", self.root / "out",
                                         api_key="k", consent_path=self.root / "pending.json")
        self.assertFalse(opened.called)
        self.assertTrue(hasattr(data_authorization, "read_consent"))


if __name__ == "__main__":
    unittest.main()
