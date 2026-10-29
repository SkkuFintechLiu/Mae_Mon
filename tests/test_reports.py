import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch
from marketlab.data import download
from marketlab.core import TaskStore
from marketlab.reports import run_research
from marketlab.data_authorization import TENCENT_PROVIDER
from tests.test_data import write_consent


class ReportTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.consent = write_consent(folder.name)
        self.grant = Path(folder.name) / "research-grant.json"
        self.grant.write_text(json.dumps({
            "authorization_id": "user-2026-10-19-backtest", "scope": ["historical_backtest"],
            "paper_trading": False, "live_trading": False, "symbols": ["sh510300", "sh510500"],
            "data_start": "2020-01-01", "data_end": "2026-01-01"}))

    def run_with_consent(self, *args, **kwargs):
        kwargs.setdefault("consent_path", self.consent)
        kwargs.setdefault("unpermitted_performance_basis", "fixture:no-real-data-rights")
        return run_research(*args, **kwargs)

    def test_data_rights_required_before_metadata_bars_tasks_or_run_directory(self):
        for body in (None, "{}", '{"status":"pending"}', "invalid-json"):
            with self.subTest(body=body), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                consent = root / "missing.json"
                if body is not None:
                    consent.write_text(body)
                output = root / "runs"
                with patch("marketlab.reports.read_snapshot_manifest") as metadata, \
                        patch("marketlab.reports.load_snapshot") as loader, \
                        patch("marketlab.reports.run_backtest") as engine, \
                        patch("marketlab.reports.TaskStore") as tasks:
                    with self.assertRaisesRegex(ValueError, "consent"):
                        run_research("must-not-read", str(output), authorization_path=str(self.grant),
                                     consent_path=consent)
                    for operation in (metadata, loader, engine, tasks):
                        operation.assert_not_called()
                self.assertFalse(output.exists())

    def test_purpose_or_expired_retention_denies_before_any_run_input_or_task(self):
        cases = [{"permitted_purposes": ["source_reconciliation"]},
                 {"external_model_processing": True}, {"retention_until": "2026-10-21"}]
        for changes in cases:
            with self.subTest(changes=changes), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                consent = write_consent(root, **changes)
                output = root / "runs"
                with patch("marketlab.data_authorization.datetime") as clock, \
                        patch("marketlab.reports.read_snapshot_manifest") as metadata, \
                        patch("marketlab.reports.load_snapshot") as loader, \
                        patch("marketlab.reports.run_backtest") as engine, \
                        patch("marketlab.reports.TaskStore") as tasks:
                    clock.now.return_value = datetime(2026, 10, 21, tzinfo=timezone.utc)
                    with self.assertRaisesRegex(ValueError, "consent"):
                        run_research("must-not-read", str(output), authorization_path=str(self.grant),
                                     consent_path=consent)
                    for operation in (metadata, loader, engine, tasks):
                        operation.assert_not_called()
                self.assertFalse(output.exists())

    def test_manifest_rights_mismatch_denies_before_loader_and_run_side_effects(self):
        base = {"provider": TENCENT_PROVIDER, "symbol": "sh510300", "first_date": "2020-01-02",
                "last_date": "2020-01-03", "requested_start": "2020-01-01", "requested_end": "2020-01-03"}
        for changes in ({"provider": "other"}, {"symbol": "sh510900"},
                        {"first_date": "2019-12-31"}, {"last_date": "2026-01-02"},
                        {"requested_start": "2019-12-31"}, {"requested_end": "2026-01-02"}):
            with self.subTest(changes=changes), tempfile.TemporaryDirectory() as folder:
                output = Path(folder) / "runs"
                with patch("marketlab.reports.read_snapshot_manifest", return_value={**base, **changes}), \
                        patch("marketlab.reports.load_snapshot") as loader, \
                        patch("marketlab.reports.run_backtest") as engine, \
                        patch("marketlab.reports.TaskStore") as tasks:
                    with self.assertRaisesRegex(ValueError, "scope"):
                        self.run_with_consent("fixture", str(output), authorization_path=str(self.grant))
                    for operation in (loader, engine, tasks):
                        operation.assert_not_called()
                self.assertFalse(output.exists())

    def test_mocked_download_to_research_preserves_rights_and_hashes(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            config = root / "config.json"
            config.write_text('{}')
            response = MagicMock()
            response.__enter__.return_value.read.return_value = json.dumps({
                "code": 0, "data": {"sh510300": {"day": [["2020-01-02", "2", "2", "3", "1", "100"]]}}}).encode()
            with patch("marketlab.data.urlopen", return_value=response) as network:
                manifest = download("sh510300", "2020-01-01", "2020-01-03", root / "snapshot",
                                    consent_path=self.consent)
                result = self.run_with_consent(str(root / "snapshot"), str(root / "runs"), str(config), str(self.grant))
                network.assert_called_once()
            destination = Path(result["directory"])
            run = json.loads((destination / "run.json").read_text())
            saved = json.loads((destination / "result.json").read_text())
            raw_consent = self.consent.read_bytes()
            self.assertEqual((destination / "data_access_consent.json").read_bytes(), raw_consent)
            record = run["data_access_consent"]
            self.assertEqual(record["sha256"], hashlib.sha256(raw_consent).hexdigest())
            self.assertEqual(record["document"], json.loads(raw_consent))
            self.assertEqual(record, manifest["data_access_consent"])
            self.assertEqual(record, saved["run"]["data_access_consent"])
            self.assertEqual(saved["data"]["data_access_consent"], manifest["data_access_consent"])
            self.assertEqual(run["status"], "completed")

    def test_authorization_is_checked_before_snapshot_or_compute(self):
        with tempfile.TemporaryDirectory() as folder:
            grant = Path(folder) / "grant.json"
            grant.write_text('{}')
            with patch('marketlab.reports.run_backtest') as engine:
                with self.assertRaisesRegex(ValueError, 'grant'):
                    self.run_with_consent('nonexistent', folder, authorization_path=str(grant))
                engine.assert_not_called()

    def test_known_510500_split_window_rejected_before_any_output(self):
        for first, last in (("2020-01-01", "2026-01-01"),
                            ("2022-08-29", "2022-08-29"),
                            ("2022-08-26", "2022-08-29")):
            with self.subTest(first=first, last=last), tempfile.TemporaryDirectory() as folder:
                grant = Path(folder) / "grant.json"
                grant.write_text(json.dumps({
                    "authorization_id": "user-2026-10-19-backtest", "scope": ["historical_backtest"],
                    "paper_trading": False, "live_trading": False, "symbols": ["sh510500"],
                    "data_start": "2020-01-01", "data_end": "2026-01-01"}))
                manifest = {"provider": TENCENT_PROVIDER, "symbol": "sh510500", "first_date": first, "last_date": last}
                output = Path(folder) / "must-not-exist"
                with patch("marketlab.reports.read_snapshot_manifest", return_value=manifest), \
                        patch("marketlab.reports.load_snapshot", return_value=([], manifest)), \
                        patch("marketlab.reports.run_backtest") as engine:
                    with self.assertRaisesRegex(ValueError, "unhandled 2022 sh510500 share split"):
                        self.run_with_consent("snapshot", str(output), config_path="must-not-read", authorization_path=str(grant))
                    engine.assert_not_called()
                self.assertFalse(output.exists())

    def test_other_windows_keep_report_receipt_and_engine_hash(self):
        for symbol, first, last in (("sh510300", "2022-01-01", "2022-12-31"),
                                    ("sh510500", "2022-01-01", "2022-08-28"),
                                    ("sh510500", "2022-08-30", "2022-12-31")):
            with self.subTest(symbol=symbol, first=first), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                grant = root / "grant.json"
                grant.write_text(json.dumps({
                    "authorization_id": "user-2026-10-19-backtest", "scope": ["historical_backtest"],
                    "paper_trading": False, "live_trading": False, "symbols": [symbol],
                    "data_start": "2020-01-01", "data_end": "2026-01-01"}))
                config = root / "config.json"
                config.write_text('{}')
                manifest = {"provider": TENCENT_PROVIDER, "symbol": symbol, "first_date": first, "last_date": last,
                            "bars_sha256": "fixture-hash", "rows": 0, "limitations": []}
                with patch("marketlab.reports.read_snapshot_manifest", return_value=manifest), \
                        patch("marketlab.reports.load_snapshot", return_value=([], manifest)), \
                        patch("marketlab.reports.run_backtest", return_value={"metrics": {}, "trades": [], "equity": []}):
                    result = self.run_with_consent("fixture-snapshot", str(root / "runs"), str(config), str(grant))
                destination = Path(result["directory"])
                body = (destination / "result.json").read_bytes()
                self.assertEqual(result["receipt"]["sha256"], hashlib.sha256(body).hexdigest())
                identity = json.loads((destination / "run.json").read_text())
                self.assertEqual(identity["return_basis"], "price_only")
                engine = Path(__file__).resolve().parents[1] / "marketlab" / "backtest.py"
                self.assertEqual(identity["engine_sha256"], hashlib.sha256(engine.read_bytes()).hexdigest())
                store = TaskStore(destination / "tasks.sqlite3")
                task = store.list_tasks()[0]
                self.assertEqual(task["status"], "completed")
                self.assertIsNone(task["lease_token"])
                self.assertEqual(store.get_artifact(task["id"])["sha256"], hashlib.sha256(body).hexdigest())

    def test_outside_scope_symbol_is_rejected_before_compute(self):
        manifest = {'provider': TENCENT_PROVIDER, 'symbol': 'sh999999', 'first_date': '2020-01-01', 'last_date': '2020-12-31'}
        with patch('marketlab.reports.read_snapshot_manifest', return_value=manifest), \
                patch('marketlab.reports.load_snapshot', return_value=([], manifest)):
            with patch('marketlab.reports.run_backtest') as engine:
                with self.assertRaisesRegex(ValueError, 'scope'):
                    self.run_with_consent('snapshot', 'unused')
                engine.assert_not_called()

    def test_explicit_action_file_is_applied_and_hashed_in_saved_run(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            grant = root / "grant.json"
            grant.write_text(json.dumps({
                "authorization_id": "user-2026-10-19-backtest", "scope": ["historical_backtest"],
                "paper_trading": False, "live_trading": False, "symbols": ["sh510300"],
                "data_start": "2024-01-01", "data_end": "2024-12-31"}))
            config = root / "config.json"
            config.write_text(json.dumps({"initial_cash": 10000, "reserve_ratio": 0,
                                         "commission_rate": 0, "min_commission": 0,
                                         "slippage_bps": 0}))
            days = [f"2024-01-{day:02d}" for day in range(1, 30)]
            bars = []
            for i, day in enumerate(days):
                close = 10 if i < 21 else 11 + (i - 21) * 0.1
                bars.append({"date": day, "open": close, "high": close + 0.5,
                             "low": close - 0.5, "close": close, "volume": 10000,
                             "symbol": "sh510300"})
            manifest = {"provider": TENCENT_PROVIDER, "symbol": "sh510300", "first_date": days[0], "last_date": days[-1],
                        "bars_sha256": "fixture-hash", "rows": len(bars), "limitations": []}
            event = {"event_id": "synthetic-1", "symbol": "sh510300", "kind": "cash_distribution",
                     "status": "synthetic", "registration_date": days[22], "ex_date": days[23],
                     "payment_date": days[25], "cash_per_unit_cny": "0.1"}
            actions = root / "actions.json"
            action_bytes = json.dumps([event]).encode()
            actions.write_bytes(action_bytes)
            with patch("marketlab.reports.read_snapshot_manifest", return_value=manifest), \
                        patch("marketlab.reports.load_snapshot", return_value=(bars, manifest)):
                result = self.run_with_consent("fixture-snapshot", str(root / "runs"), str(config),
                                      str(grant), actions_path=str(actions))
            destination = Path(result["directory"])
            identity = json.loads((destination / "run.json").read_text())
            saved_result = json.loads((destination / "result.json").read_text())
            self.assertEqual((destination / "actions.json").read_bytes(), action_bytes)
            self.assertEqual(identity["action_files"], {"actions.json": hashlib.sha256(action_bytes).hexdigest()})
            self.assertIsNone(identity["split_adjustment_applied"])
            self.assertEqual(identity["return_basis"], "cash_dividend_included_single_price_source")
            self.assertEqual(saved_result["run"]["action_files"], identity["action_files"])
            self.assertEqual(saved_result["metrics"]["return_basis"], identity["return_basis"])
            self.assertGreater(float(saved_result["metrics"]["cash_dividends"]), 0)
            self.assertIn("actions.json", (destination / "review.md").read_text())

    def test_explicit_split_runs_on_split_only_adjusted_bars_without_touching_the_snapshot(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            grant = root / "grant.json"
            grant.write_text(json.dumps({
                "authorization_id": "user-2026-10-19-backtest", "scope": ["historical_backtest"],
                "paper_trading": False, "live_trading": False, "symbols": ["sh510300"],
                "data_start": "2024-01-01", "data_end": "2024-12-31"}))
            config = root / "config.json"
            config.write_text(json.dumps({"initial_cash": 10000, "reserve_ratio": 0,
                                         "commission_rate": 0, "min_commission": 0,
                                         "slippage_bps": 0}))
            days = [f"2024-01-{day:02d}" for day in range(1, 30)]
            bars = []
            for i, day in enumerate(days):
                close = 10 if i < 21 else 11 + (i - 21) * 0.1
                bars.append({"date": day, "open": close, "high": close + 0.5,
                             "low": close - 0.5, "close": close, "volume": 10000,
                             "symbol": "sh510300"})
            original = json.loads(json.dumps(bars))
            manifest = {"provider": TENCENT_PROVIDER, "symbol": "sh510300", "first_date": days[0],
                        "last_date": days[-1], "bars_sha256": "fixture-hash", "rows": len(bars),
                        "limitations": []}
            split = {"event_id": "synthetic-split", "symbol": "sh510300", "kind": "share_split",
                     "status": "synthetic", "processing_date": days[22], "ex_date": days[23],
                     "ratio": "1.5", "fractional_units": "rounded_up_to_whole_share_per_holder"}
            splits = root / "splits.json"
            split_bytes = json.dumps([split]).encode()
            splits.write_bytes(split_bytes)
            with patch("marketlab.reports.read_snapshot_manifest", return_value=manifest), \
                        patch("marketlab.reports.load_snapshot", return_value=(bars, manifest)):
                result = self.run_with_consent("fixture-snapshot", str(root / "runs"), str(config),
                                               str(grant), splits_path=str(splits))
            self.assertEqual(bars, original)
            destination = Path(result["directory"])
            identity = json.loads((destination / "run.json").read_text())
            saved = json.loads((destination / "result.json").read_text())
            self.assertIs(identity["split_adjustment_applied"], True)
            self.assertEqual(identity["price_basis"], "split_only")
            self.assertEqual(identity["return_basis"], "price_only")
            self.assertEqual(saved["metrics"]["price_basis"], "split_only")
            self.assertIs(saved["split_adjustment"]["dividend_adjusted"], False)
            self.assertEqual((destination / "splits.json").read_bytes(), split_bytes)
            self.assertIn("仅拆分复权", (destination / "review.md").read_text())
            self.assertNotIn("价格与信号未复权调整", (destination / "review.md").read_text())

    def test_split_only_snapshot_manifest_and_conversion_events_are_still_refused(self):
        manifest = {"provider": TENCENT_PROVIDER, "symbol": "sh510300", "first_date": "2024-01-01",
                    "last_date": "2024-01-29", "bars_sha256": "x", "rows": 1, "limitations": []}
        for adjustment in ("split_only", "qfq", "hfq"):
            with self.subTest(adjustment), patch("marketlab.reports.read_snapshot_manifest",
                                                  return_value={**manifest, "adjustment": adjustment}):
                with self.assertRaises(ValueError):
                    self.run_with_consent("fixture-snapshot", "unused")

    def test_510500_split_window_needs_the_matching_2022_event_and_2015_conversion_stays_refused(self):
        """Only the matching 2022-08-26 event unlocks the window; synthetic bars, no real data."""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            grant = root / "grant.json"
            grant.write_text(json.dumps({
                "authorization_id": "user-2026-10-19-backtest", "scope": ["historical_backtest"],
                "paper_trading": False, "live_trading": False, "symbols": ["sh510500"],
                "data_start": "2022-01-01", "data_end": "2022-12-31"}))
            config = root / "config.json"
            config.write_text(json.dumps({"initial_cash": 10000, "reserve_ratio": 0, "commission_rate": 0,
                                          "min_commission": 0, "slippage_bps": 0}))
            # Trading sessions only: 2022-08-26 (Friday) to 2022-08-29 (Monday).
            days = ["2022-08-22", "2022-08-23", "2022-08-24", "2022-08-25", "2022-08-26",
                    "2022-08-29", "2022-08-30", "2022-08-31"]
            bars = [{"date": day, "open": 7.0, "high": 7.2, "low": 6.8, "close": 7.0,
                     "volume": 10000, "symbol": "sh510500"} for day in days]
            manifest = {"provider": TENCENT_PROVIDER, "symbol": "sh510500", "first_date": days[0],
                        "last_date": days[-1], "bars_sha256": "fixture-hash", "rows": len(bars),
                        "limitations": []}
            split = {"event_id": "synthetic-split", "symbol": "sh510500", "kind": "share_split",
                     "status": "synthetic", "processing_date": "2022-08-26", "ex_date": "2022-08-29",
                     "ratio": "1.5", "fractional_units": "rounded_up_to_whole_share_per_holder"}
            wrong = root / "wrong-split.json"
            # Valid event, but not the 2022-08-26 split the window contains.
            wrong.write_text(json.dumps([{**split, "processing_date": "2022-08-22", "ex_date": "2022-08-23"}]))
            splits = root / "splits.json"
            splits.write_text(json.dumps([split]))
            with patch("marketlab.reports.read_snapshot_manifest", return_value=manifest), \
                        patch("marketlab.reports.load_snapshot", return_value=(bars, manifest)):
                with self.assertRaisesRegex(ValueError, "unhandled 2022 sh510500 share split"):
                    self.run_with_consent("fixture-snapshot", str(root / "must-not-exist"), str(config),
                                          str(grant), splits_path=str(wrong))
                with self.assertRaisesRegex(ValueError, "unhandled 2022 sh510500 share split"):
                    self.run_with_consent("fixture-snapshot", str(root / "must-not-exist"), str(config), str(grant))
                self.assertFalse((root / "must-not-exist").exists())
                result = self.run_with_consent("fixture-snapshot", str(root / "runs"), str(config),
                                               str(grant), splits_path=str(splits))
                self.assertIs(json.loads((Path(result["directory"]) / "run.json").read_text())
                              ["split_adjustment_applied"], True)
                # 2015-04-15 share_conversion: the matching event is required, and synthetic bars only.
                old = {**manifest, "first_date": "2015-04-10", "last_date": "2015-04-20"}
            old_days = ["2015-04-10", "2015-04-15", "2015-04-16", "2015-04-17", "2015-04-20"]
            old_bars = [{**bar, "date": day} for bar, day in zip(bars, old_days)]
            conversion = {"event_id": "synthetic-conversion", "symbol": "sh510500", "kind": "share_conversion",
                          "status": "synthetic", "processing_date": "2015-04-14", "ex_date": "2015-04-15",
                          "conversion_ratio": "0.28032483",
                          "conversion_ratio_precision": "rounded_to_8_decimal_places",
                          "fractional_units": "truncated_to_whole_unit_per_holder"}
            conversions = root / "conversion.json"
            conversions.write_text(json.dumps([conversion]))
            grant.write_text(json.dumps({**json.loads(grant.read_text()), "data_start": "2015-01-01"}))
            with patch("marketlab.reports.read_snapshot_manifest", return_value=old), \
                        patch("marketlab.reports.load_snapshot", return_value=(old_bars, old)):
                # The data-authorization scope guard is untouched: real consent still blocks 2015.
                with self.assertRaisesRegex(ValueError, "outside data access consent"):
                    self.run_with_consent("fixture-snapshot", str(root / "no-consent"), str(config), str(grant),
                                          splits_path=str(conversions))
            with patch("marketlab.reports.read_snapshot_manifest", return_value=old), \
                        patch("marketlab.reports.check_snapshot_access"), \
                        patch("marketlab.reports.load_snapshot", return_value=(old_bars, old)):
                with self.assertRaisesRegex(ValueError, "unhandled 2015 sh510500 share conversion"):
                    self.run_with_consent("fixture-snapshot", str(root / "must-not-exist-2015"),
                                          str(config), str(grant))
                self.assertFalse((root / "must-not-exist-2015").exists())
                result = self.run_with_consent("fixture-snapshot", str(root / "runs-2015"), str(config),
                                               str(grant), splits_path=str(conversions))
                saved = json.loads((Path(result["directory"]) / "result.json").read_text())
                self.assertEqual(saved["splits"][0]["kind"], "share_conversion")
                self.assertEqual(saved["metrics"]["price_basis"], "split_only")

    def test_performance_use_requires_its_own_grant_not_just_data_consent(self):
        """Data-in-model use and price-performance use are separate permissions."""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            grant = root / "grant.json"
            grant.write_text(json.dumps({
                "authorization_id": "user-2026-10-19-backtest", "scope": ["historical_backtest"],
                "paper_trading": False, "live_trading": False, "symbols": ["sh510300"],
                "data_start": "2024-01-01", "data_end": "2024-12-31"}))
            days = ["2024-01-02", "2024-01-03"]
            bars = [{"date": day, "open": 10.0, "high": 10.5, "low": 9.5, "close": 10.0,
                     "volume": 1000, "symbol": "sh510300"} for day in days]
            manifest = {"provider": TENCENT_PROVIDER, "symbol": "sh510300", "first_date": days[0],
                        "last_date": days[-1], "bars_sha256": "fixture-hash", "rows": len(bars),
                        "limitations": []}
            with patch("marketlab.reports.read_snapshot_manifest", return_value=manifest), \
                    patch("marketlab.reports.load_snapshot", return_value=(bars, manifest)):
                # No grant for derived use and no label: refused before any run directory.
                with self.assertRaisesRegex(ValueError, "performance-use grant"):
                    run_research("fixture-snapshot", str(root / "runs"), authorization_path=str(grant),
                                 consent_path=self.consent)
                self.assertFalse((root / "runs").exists())
                # The use grant alone is not enough: without a recorded licensed source the
                # run stays non-authoritative, and a label on it would be misleading.
                comparison = root / "comparison.json"
                comparison.write_text(json.dumps({"sources": [
                    {"name": "fixture", "kind": "provider_licensed", "provider": "fixture.example",
                     "symbol": "sh510300", "first_date": days[0], "last_date": days[-1],
                     "bars_sha256": "fixture", "permitted": True}]}))
                permitted = write_consent(folder,
                                          permitted_purposes=["local_historical_research",
                                                              "derived_historical_use"])
                # Now permitted, so labelling it as non-authoritative is refused as misleading.
                with self.assertRaisesRegex(ValueError, "only applies to unpermitted prices"):
                    run_research("fixture-snapshot", str(root / "runs"), authorization_path=str(grant),
                                 consent_path=permitted, comparison_path=str(comparison),
                                 unpermitted_performance_basis="fixture:no-real-data-rights")
                self.assertFalse((root / "runs").exists())
                authorised = run_research("fixture-snapshot", str(root / "runs"),
                                          authorization_path=str(grant), consent_path=permitted,
                                          comparison_path=str(comparison))
            authorised_identity = json.loads((Path(authorised["directory"]) / "run.json").read_text())
            self.assertIs(authorised_identity["performance_use_permitted"], True)
            self.assertEqual(authorised_identity["source_coverage"]["performance_basis"],
                             "licensed_source_covers_window")
            self.assertEqual(len(authorised_identity["source_coverage"]["sources"]), 1)
            with tempfile.TemporaryDirectory() as other:
                # Not permitted but labelled: the run is recorded as non-authoritative.
                with patch("marketlab.reports.read_snapshot_manifest", return_value=manifest), \
                        patch("marketlab.reports.load_snapshot", return_value=(bars, manifest)):
                    result = run_research("fixture-snapshot", str(Path(other) / "runs"),
                                          authorization_path=str(grant), consent_path=self.consent,
                                          unpermitted_performance_basis="fixture:no-real-data-rights")
                    identity = json.loads((Path(result["directory"]) / "run.json").read_text())
                saved = json.loads((Path(result["directory"]) / "result.json").read_text())
                self.assertIs(identity["performance_use_permitted"], False)
                self.assertEqual(identity["unpermitted_performance_basis"], "fixture:no-real-data-rights")
                self.assertIs(saved["permission"]["performance_use_permitted"], False)
                self.assertIn("不构成授权或可引用的绩效结论",
                              (Path(result["directory"]) / "review.md").read_text())

    def test_issuer_snapshot_wrapper_is_rejected_before_run_directory_creation(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            grant = root / "grant.json"
            grant.write_text(json.dumps({
                "authorization_id": "user-2026-10-19-backtest", "scope": ["historical_backtest"],
                "paper_trading": False, "live_trading": False, "symbols": ["sh510300"],
                "data_start": "2024-01-01", "data_end": "2024-12-31"}))
            wrapper = root / "issuer_events.json"
            wrapper.write_text(json.dumps({"status": "ISSUER_NOTICES_ARCHIVED_NOT_LEDGER_READY",
                                           "not_for_backtest_until_complete": True, "events": []}))
            bars = [{"date": "2024-01-01", "open": 10, "high": 11, "low": 9,
                     "close": 10, "volume": 1000, "symbol": "sh510300"}]
            manifest = {"provider": TENCENT_PROVIDER, "symbol": "sh510300", "first_date": "2024-01-01", "last_date": "2024-01-01"}
            output = root / "runs"
            with patch("marketlab.reports.read_snapshot_manifest", return_value=manifest), \
                        patch("marketlab.reports.load_snapshot", return_value=(bars, manifest)):
                with self.assertRaisesRegex(ValueError, "explicit JSON list"):
                    self.run_with_consent("fixture-snapshot", str(output), authorization_path=str(grant),
                                  actions_path=str(wrapper))
            self.assertFalse(output.exists())
