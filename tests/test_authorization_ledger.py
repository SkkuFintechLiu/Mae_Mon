"""Persistent operator assertions remain scoped and subordinate to runtime limits."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from marketlab.research_permissions import AuthorizationLedger, PermissionManager, ROOT


def grant_for(root, **changes):
    return {"authorization_id": "code-approval", "project": "marketlab", "source": "local_project",
            "operation": "test", "purpose": "compatibility", "paths": [str(root)],
            "basis": "explicit user request", "valid_from": "2020-01-01",
            "valid_until": "2099-01-01", **changes}


def request_for(root, **changes):
    return {key: value for key, value in grant_for(root, **changes).items()
            if key in {"project", "source", "operation", "purpose", "paths", "scope"}}


class AuthorizationLedgerTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.path = self.root / "queue.sqlite3"

    def test_persistence_reuse_and_other_tables(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("CREATE TABLE queue (id INTEGER)")
            db.execute("INSERT INTO queue VALUES (1)")
        ledger = AuthorizationLedger(self.path)
        before = ledger.fingerprint()
        ledger.record_grant(grant_for(self.root))
        recorded = ledger.fingerprint()
        self.assertNotEqual(before, recorded)
        ledger.record_grant(grant_for(self.root))
        self.assertEqual(ledger.fingerprint(), recorded)
        restarted = AuthorizationLedger(self.path)
        for task, session, role in (("a", "one", "worker"), ("b", "two", "reviewer")):
            self.assertTrue(restarted.authorize({**request_for(self.root), "task": task,
                                                "session": session, "role": role})["allowed"])
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT id FROM queue").fetchall(), [(1,)])

    def test_revocation_cannot_be_reimported_or_overridden(self):
        ledger = AuthorizationLedger(self.path)
        grant = grant_for(self.root)
        ledger.record_grant(grant)
        before = ledger.fingerprint()
        self.assertTrue(ledger.revoke(grant["authorization_id"], "user withdrawal"))
        self.assertNotEqual(before, ledger.fingerprint())
        self.assertFalse(ledger.revoke(grant["authorization_id"]))
        ledger.record_grant(grant)
        self.assertFalse(ledger.check(request_for(self.root))["allowed"])
        with self.assertRaisesRegex(ValueError, "different grant"):
            ledger.record_grant({**grant, "valid_until": "2098-01-01"})
        ledger.record_grant({**grant, "authorization_id": "independent"})
        self.assertFalse(ledger.check({**request_for(self.root),
                                      "authorization_id": "code-approval"})["allowed"])

    def test_scope_symlinks_pending_and_external_boundaries(self):
        root, outside = self.root / "project", self.root / "private"
        root.mkdir()
        outside.mkdir()
        (root / "escape").symlink_to(outside, target_is_directory=True)
        ledger = AuthorizationLedger(self.path)
        ledger.record_grant(grant_for(root))
        ledger.record_grant(grant_for(outside, authorization_id="unrelated", status="pending"))
        request = request_for(root)
        self.assertTrue(ledger.check(request)["allowed"])
        self.assertTrue(ledger.check({**request, "paths": [str(root / "nested" / "test.py")]})["allowed"])
        for paths in ([str(root / "escape" / "secret")], [str(root / ".." / "private")],
                      [str(self.root / "project-sibling")], []):
            self.assertFalse(ledger.check({**request, "paths": paths})["allowed"])
        for field in ("project", "source", "operation", "purpose"):
            self.assertFalse(ledger.check({**request, field: "other"})["allowed"])
        for boundary in ("harness_allowed", "os_allowed", "provider_allowed"):
            self.assertFalse(ledger.check({**request, boundary: False})["allowed"])
        self.assertFalse(ledger.check(request_for(outside))["allowed"])

    def test_exclusive_utc_expiration_and_strict_dates(self):
        today = datetime.now(timezone.utc).date()
        ledger = AuthorizationLedger(self.path)
        ledger.record_grant(grant_for(self.root, valid_until=today.isoformat()))
        self.assertFalse(ledger.check(request_for(self.root))["allowed"])
        ledger.record_grant(grant_for(self.root, authorization_id="future",
                                     valid_from=(today + timedelta(days=1)).isoformat()))
        self.assertFalse(ledger.check(request_for(self.root))["allowed"])
        for day in ("2026-02-30", "20260101", "2026-1-01", "2026-W01-1", "tomorrow", None):
            with self.assertRaises(ValueError):
                ledger.record_grant(grant_for(self.root, authorization_id="bad", valid_until=day))

    def test_fingerprint_changes_on_expiration(self):
        class Clock(datetime):
            day = "2026-10-25"

            @classmethod
            def now(cls, tz=None):
                return datetime.fromisoformat(cls.day + "T00:00:00+00:00")

        with patch("marketlab.research_permissions.datetime", Clock):
            ledger = AuthorizationLedger(self.path)
            ledger.record_grant(grant_for(self.root, valid_until="2026-10-26"))
            fingerprint = ledger.fingerprint()
            self.assertTrue(ledger.check(request_for(self.root))["allowed"])
            Clock.day = "2026-10-26"
            self.assertNotEqual(ledger.fingerprint(), fingerprint)
            self.assertFalse(ledger.check(request_for(self.root))["allowed"])

    def test_symbol_and_disjoint_date_scopes(self):
        ledger = AuthorizationLedger(self.path)
        ledger.record_grant(grant_for(self.root, scope={"symbols": ["sh.510300"], "windows": [
            ["2018-01-01", "2021-12-31"], ["2023-01-01", "2023-12-31"]]}))
        request = request_for(self.root, scope={"symbols": ["sh.510300"],
                                               "windows": [["2023-01-01", "2023-12-31"]]})
        self.assertTrue(ledger.check(request)["allowed"])
        for scope in ({}, {"symbols": ["sh.510500"], "windows": [["2023-01-01", "2023-12-31"]]},
                      {"symbols": ["sh.510300"], "windows": [["2021-01-01", "2023-12-31"]]},
                      {"symbols": ["sh.510300"], "windows": [["2023-02-30", "2023-12-31"]]}):
            self.assertFalse(ledger.check({**request, "scope": scope})["allowed"])

    def test_project_grant_revocation_cannot_be_bypassed_from_another_worktree(self):
        task = {"name": "validation_regime_diagnosis", "payload": {
            "symbols": ["sh.510300"], "start": "2023-01-01", "end": "2023-12-31"}}
        source_root = ROOT.resolve()
        with patch("marketlab.research_permissions.StorageManager",
                   return_value=SimpleNamespace(source_root=source_root)):
            for index in (1, 2):
                worktree = self.root / f"worktree-{index}"
                config = worktree / "config"
                config.mkdir(parents=True)
                grant = config / "research_authorization.autonomous_v1.json"
                consent = config / "data_access_consent.baostock_etf_research.json"
                grant.write_bytes((ROOT / "config" / grant.name).read_bytes())
                consent.write_bytes((ROOT / "config" / consent.name).read_bytes())
                with patch("marketlab.research_permissions.ROOT", worktree):
                    manager = PermissionManager(grant, consent, ledger_path=self.path)
                    decision = manager.check(task)
                if index == 1:
                    self.assertTrue(decision["allowed"])
                    with closing(sqlite3.connect(self.path)) as db:
                        authorization_id, document = db.execute(
                            "SELECT authorization_id,document FROM authorization_ledger").fetchone()
                    self.assertEqual(json.loads(document)["project"], str(source_root))
                    manager.ledger.revoke(authorization_id)
                else:
                    self.assertFalse(decision["allowed"])
                    self.assertEqual(decision["reason"], "authorization_revoked_or_expired")

    def test_manager_legacy_decision_unchanged_and_revocation_persisted(self):
        task = {"name": "validation_regime_diagnosis", "payload": {
            "symbols": ["sh.510300"], "start": "2023-01-01", "end": "2023-12-31"}}
        legacy = PermissionManager(ledger_path=None)
        manager = PermissionManager(ledger_path=self.path)
        self.assertEqual(manager.check(task), legacy.check(task))
        fingerprint = manager.fingerprint()
        self.assertEqual(manager.check({**task, "session_id": "different", "role": "other"}), legacy.check(task))
        self.assertEqual(manager.fingerprint(), fingerprint)
        with closing(sqlite3.connect(self.path)) as db:
            authorization_id, document = db.execute(
                "SELECT authorization_id, document FROM authorization_ledger").fetchone()
        recorded = json.loads(document)
        self.assertEqual(recorded["resource_type"], "research_policy_scope")
        self.assertEqual(set(recorded["paths"]),
                         {str(manager.grant_path.resolve()), str(manager.consent_path.resolve())})
        manager.ledger.revoke(authorization_id)
        self.assertNotEqual(manager.fingerprint(), fingerprint)
        self.assertFalse(PermissionManager(ledger_path=self.path).check(task)["allowed"])
        self.assertTrue(legacy.check(task)["allowed"])

    def test_default_project_manager_shares_persisted_revocation(self):
        AuthorizationLedger(self.path)
        task = {"name": "validation_regime_diagnosis", "payload": {
            "symbols": ["sh.510300"], "start": "2023-01-01", "end": "2023-12-31"}}
        with patch("marketlab.research_permissions.DEFAULT_LEDGER", self.path):
            manager = PermissionManager()
            self.assertEqual(manager.ledger.path, self.path)
            self.assertEqual(manager.check(task), PermissionManager(ledger_path=None).check(task))
            with closing(sqlite3.connect(self.path)) as db:
                authorization_id = db.execute("SELECT authorization_id FROM authorization_ledger").fetchone()[0]
            self.assertTrue(manager.ledger.revoke(authorization_id))
            self.assertFalse(PermissionManager().check(task)["allowed"])
            self.assertTrue(PermissionManager(ledger_path=None).check(task)["allowed"])

    def test_auto_ledger_is_project_only_and_missing_project_ledger_fails_closed(self):
        grant, consent = self.root / "grant.json", self.root / "consent.json"
        grant.write_bytes((ROOT / "config/research_authorization.autonomous_v1.json").read_bytes())
        consent.write_bytes((ROOT / "config/data_access_consent.baostock_etf_research.json").read_bytes())
        with patch("marketlab.research_permissions.DEFAULT_LEDGER", self.path):
            self.assertIsNone(PermissionManager(grant, consent).ledger)
            self.assertIsNone(PermissionManager(ledger_path=None).ledger)
            self.assertFalse(self.path.exists())
            with self.assertRaisesRegex(ValueError, "ledger is unavailable"):
                PermissionManager()
            self.assertFalse(self.path.exists())
            self.assertIsNotNone(PermissionManager(grant, consent, ledger_path=self.path).ledger)
            manager = PermissionManager()
            self.assertTrue(self.path.resolve().is_relative_to(self.root.resolve()))
            self.path.unlink()
            with self.assertRaises(sqlite3.OperationalError):
                manager.ledger.fingerprint()
            self.assertFalse(self.path.exists())

    def test_manager_revalidates_files_and_never_broadens_market_grant(self):
        grant, consent = self.root / "grant.json", self.root / "consent.json"
        grant.write_bytes((ROOT / "config/research_authorization.autonomous_v1.json").read_bytes())
        consent.write_bytes((ROOT / "config/data_access_consent.baostock_etf_research.json").read_bytes())
        manager = PermissionManager(grant, consent, ledger_path=self.path)
        task = {"name": "validation_regime_diagnosis", "payload": {
            "symbols": ["sh.510300"], "start": "2023-01-01", "end": "2023-12-31"}}
        self.assertTrue(manager.check(task)["allowed"])
        for start in ("2023-02-30", "20230101", "2022-01-01"):
            self.assertFalse(manager.check({**task, "payload": {**task["payload"], "start": start}})["allowed"])
        before = manager.fingerprint()
        altered = json.loads(grant.read_text())
        altered["market_data_network_collection"] = True
        grant.write_text(json.dumps(altered))
        self.assertNotEqual(manager.fingerprint(), before)
        with self.assertRaisesRegex(ValueError, "authorization"):
            manager.check(task)


if __name__ == "__main__":
    unittest.main()
