import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch
from marketlab.data import download, validate_bars, load_snapshot
from marketlab.data_authorization import TENCENT_PROVIDER, read_consent


def write_consent(root, **changes):
    """Synthetic permission fixture only; never grants rights to real data."""
    consent = {"schema_version": 1, "status": "granted", "provider": TENCENT_PROVIDER,
               "symbols": ["sh510300", "sh510500"], "data_start": "2020-01-01", "data_end": "2026-01-01",
               "local_raw_storage": True, "derived_historical_use": True, "redistribution": False,
               "license_or_permission_reference": "synthetic-fixture-only:no-real-data-rights",
               "permitted_purposes": ["local_historical_research"],
               "external_model_processing": False, "retention_until": "9999-12-31"}
    consent.update(changes)
    path = Path(root) / "consent.json"
    path.write_text(json.dumps(consent))
    return path


class DataTests(unittest.TestCase):
    def test_validation_rejects_duplicates_and_nonfinite(self):
        bar = dict(date="2020-01-02", open=2., high=3., low=1., close=2., volume=100)
        validate_bars([bar])
        with self.assertRaises(ValueError):
            validate_bars([bar, bar])
        with self.assertRaises(ValueError):
            validate_bars([{**bar, "close": float("nan")}])
        with self.assertRaises(ValueError):
            validate_bars([{**bar, "volume": -1}])

    def test_snapshot_hash_guard(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            consent = write_consent(root)
            (root / "bars.json").write_text("[]")
            (root / "manifest.json").write_text(json.dumps({
                "provider": TENCENT_PROVIDER, "symbol": "sh510300", "first_date": "2020-01-02",
                "last_date": "2020-01-02", "bars_sha256": "wrong", "sources": []}))
            with self.assertRaisesRegex(ValueError, "hash mismatch"):
                load_snapshot(root, consent_path=consent)

    def test_default_policy_denies_before_network_output_or_snapshot_metadata(self):
        with tempfile.TemporaryDirectory() as folder, patch("marketlab.data.urlopen") as network, \
                patch("marketlab.data.read_snapshot_manifest") as metadata:
            output = Path(folder) / "not-created"
            with self.assertRaisesRegex(ValueError, "pending/deny"):
                download("sh510300", "2020-01-01", "2020-01-03", output)
            with self.assertRaisesRegex(ValueError, "pending/deny"):
                load_snapshot("not-read")
            self.assertFalse(output.exists())
            network.assert_not_called()
            metadata.assert_not_called()

    def test_missing_and_malformed_consent_denies_before_side_effects(self):
        bodies = [None, "not-json", "[]", '{}', '{"status":"granted","status":"pending"}',
                  '{"status":"pending","status":"granted"}', '{"status":NaN}', b"\xff"]
        for body in bodies:
            with self.subTest(body=body), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                consent = root / "missing.json"
                if body is not None:
                    consent.write_bytes(body if isinstance(body, bytes) else body.encode())
                with patch("marketlab.data.urlopen") as network, \
                        patch("marketlab.data.read_snapshot_manifest") as metadata:
                    with self.assertRaisesRegex(ValueError, "consent|range"):
                        download("sh510300", "2020-01-01", "2020-01-03", root / "output", consent_path=consent)
                    with self.assertRaises(ValueError):
                        load_snapshot(root, consent_path=consent)
                    network.assert_not_called()
                    metadata.assert_not_called()
                self.assertFalse((root / "output").exists())

    def test_invalid_or_out_of_scope_grants_deny_download_before_side_effects(self):
        cases = [{"status": "pending"}, {"status": "denied"}, {"schema_version": True},
                 {"provider": "tencent"}, {"symbols": ["sh510500"]}, {"symbols": "sh510300"},
                 {"symbols": ["sh510300", "sh510300"]}, {"data_start": "2020-01-02"},
                 {"data_end": "2020-01-02"}, {"data_end": "2019-12-31"},
                 {"data_start": "20200101"}, {"local_raw_storage": False},
                 {"derived_historical_use": 1}, {"redistribution": True},
                 {"redistribution": 0}, {"license_or_permission_reference": "  "}]
        for changes in cases:
            with self.subTest(changes=changes), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                consent = write_consent(root, **changes)
                with patch("marketlab.data.urlopen") as network:
                    with self.assertRaises(ValueError):
                        download("sh510300", "2020-01-01", "2020-01-03", root / "output", consent_path=consent)
                    network.assert_not_called()
                self.assertFalse((root / "output").exists())

    def test_invalid_purposes_retention_or_external_pairing_denies_before_side_effects(self):
        cases = [{"permitted_purposes": None}, {"permitted_purposes": []},
                 {"permitted_purposes": "local_historical_research"},
                 {"permitted_purposes": ["source_reconciliation"]},
                 {"permitted_purposes": ["local_historical_research", "local_historical_research"]},
                 {"permitted_purposes": ["local_historical_research", "unknown"]},
                 {"permitted_purposes": ["local_historical_research", 1]},
                 {"permitted_purposes": ["local_historical_research", {}]},
                 {"permitted_purposes": ["local_historical_research", "isolated_x1_review"]},
                 {"external_model_processing": True}, {"external_model_processing": 0},
                 {"external_model_processing": 1}, {"external_model_processing": "false"},
                 {"external_model_processing": None}, {"retention_until": None},
                 {"retention_until": True}, {"retention_until": "99991231"},
                 {"retention_until": "2026-02-29"}, {"retention_until": "2020-01-01"}]
        for changes in cases:
            with self.subTest(changes=changes), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                consent = write_consent(root, **changes)
                with patch("marketlab.data.urlopen") as network, \
                        patch("marketlab.data.read_snapshot_manifest") as metadata:
                    with self.assertRaises(ValueError):
                        download("sh510300", "2020-01-01", "2020-01-03", root / "output", consent_path=consent)
                    with self.assertRaises(ValueError):
                        load_snapshot(root, consent_path=consent)
                    network.assert_not_called()
                    metadata.assert_not_called()
                self.assertFalse((root / "output").exists())

    def test_new_purpose_and_retention_fields_cannot_be_omitted(self):
        for field in ("permitted_purposes", "external_model_processing", "retention_until"):
            with self.subTest(field=field), tempfile.TemporaryDirectory() as folder:
                consent = write_consent(folder)
                document = json.loads(consent.read_bytes())
                del document[field]
                consent.write_text(json.dumps(document))
                with self.assertRaises(ValueError):
                    read_consent(consent)

    def test_allowed_purpose_pairings_preserve_exact_policy_bytes(self):
        for purposes, external in ((["local_historical_research"], False),
                                   (["local_historical_research", "source_reconciliation"], False),
                                   (["local_historical_research", "isolated_x1_review"], True),
                                   (["local_historical_research", "source_reconciliation", "isolated_x1_review"], True)):
            with self.subTest(purposes=purposes), tempfile.TemporaryDirectory() as folder:
                path = write_consent(folder, permitted_purposes=purposes, external_model_processing=external)
                raw, consent = read_consent(path)
                self.assertEqual(raw, path.read_bytes())
                self.assertEqual(consent["permitted_purposes"], purposes)
                self.assertIs(consent["external_model_processing"], external)

    def test_retention_expiry_is_exclusive_utc_and_rechecked_before_access(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            consent = write_consent(root, retention_until="2026-10-21")
            with patch("marketlab.data_authorization.datetime") as clock:
                clock.now.return_value = datetime(2026, 10, 20, 23, 59, 59, tzinfo=timezone.utc)
                read_consent(consent)
                clock.now.assert_called_with(timezone.utc)
                for day in (21, 22):
                    clock.now.return_value = datetime(2026, 10, day, tzinfo=timezone.utc)
                    with self.subTest(day=day), patch("marketlab.data.urlopen") as network, \
                            patch("marketlab.data.read_snapshot_manifest") as metadata:
                        with self.assertRaisesRegex(ValueError, "retention_until expired"):
                            download("sh510300", "2020-01-01", "2020-01-03", root / "output", consent_path=consent)
                        with self.assertRaisesRegex(ValueError, "retention_until expired"):
                            load_snapshot(root, consent_path=consent)
                        network.assert_not_called()
                        metadata.assert_not_called()
                    self.assertFalse((root / "output").exists())

    def test_snapshot_scope_checked_before_reading_bars_or_raw(self):
        base = {"provider": TENCENT_PROVIDER, "symbol": "sh510300", "first_date": "2020-01-02",
                "last_date": "2020-01-03", "requested_start": "2020-01-01", "requested_end": "2020-01-03"}
        cases = [{"provider": "different source"}, {"symbol": "sh999999"},
                 {"first_date": "2019-12-31"}, {"last_date": "2026-01-02"},
                 {"requested_start": "2019-12-31"}, {"requested_end": "2026-01-02"}]
        for changes in cases:
            with self.subTest(changes=changes), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                consent = write_consent(root)
                (root / "manifest.json").write_text(json.dumps({**base, **changes}))
                with patch.object(Path, "read_bytes", side_effect=AssertionError("market-data read")):
                    with self.assertRaisesRegex(ValueError, "scope"):
                        load_snapshot(root, consent_path=consent)

    def test_false_scope_metadata_cannot_release_out_of_scope_bars(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            consent = write_consent(root)
            body = json.dumps([dict(date="2026-01-02", open=2, close=2, high=3, low=1, volume=100)]).encode()
            (root / "bars.json").write_bytes(body)
            (root / "manifest.json").write_text(json.dumps({
                "provider": TENCENT_PROVIDER, "symbol": "sh510300", "first_date": "2020-01-02",
                "last_date": "2020-01-02", "bars_sha256": hashlib.sha256(body).hexdigest(), "sources": []}))
            with self.assertRaisesRegex(ValueError, "date metadata does not match bars"):
                load_snapshot(root, consent_path=consent)

    def test_mocked_provider_archives_exact_consent_and_reload_requires_current_grant(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            consent = write_consent(root)
            raw_consent = consent.read_bytes()
            response = MagicMock()
            response.__enter__.return_value.read.return_value = json.dumps({
                "code": 0, "data": {"sh510300": {"day": [["2020-01-02", "2", "2", "3", "1", "100"]]}}}).encode()
            with patch("marketlab.data.urlopen", return_value=response) as network:
                manifest = download("sh510300", "2020-01-01", "2020-01-03", root / "snapshot", consent_path=consent)
                network.assert_called_once()
            archived = manifest["data_access_consent"]
            self.assertEqual(archived["document"], json.loads(raw_consent))
            self.assertEqual(archived["sha256"], hashlib.sha256(raw_consent).hexdigest())
            self.assertEqual((root / "snapshot" / archived["file"]).read_bytes(), raw_consent)
            bars, loaded = load_snapshot(root / "snapshot", consent_path=consent)
            self.assertEqual(len(bars), 1)
            self.assertEqual(loaded, manifest)
            write_consent(root, status="pending")
            with patch.object(Path, "read_bytes", side_effect=AssertionError("market-data read")):
                with self.assertRaisesRegex(ValueError, "pending/deny"):
                    load_snapshot(root / "snapshot", consent_path=consent)
            write_consent(root)
            (root / "snapshot" / archived["file"]).write_text('{}')
            with self.assertRaisesRegex(ValueError, "consent hash/document mismatch"):
                load_snapshot(root / "snapshot", consent_path=consent)
