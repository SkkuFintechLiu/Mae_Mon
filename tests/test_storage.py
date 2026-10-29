"""Storage migration and write verification run only in controlled temporary projects."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from marketlab.storage import StorageError, StorageManager, archive_database_path, connect_database, database_path


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class StorageTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.temporary = Path(temporary.name).resolve()
        self.project = self.temporary / "original"
        self.project.mkdir()
        self.backups = self.project / ".marketlab/backups"
        self.backups.mkdir(parents=True)
        self.active = "active-v4"
        names = [self.active + "/queue.sqlite3", self.active + "/memory.sqlite3"] + [
            f"history-{index}/queue.sqlite3" for index in range(13)]
        inventory = []
        self.original_hashes = {}
        for index, name in enumerate(names):
            original = self.project / "runs" / name
            original.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(original)) as db, db:
                db.execute("CREATE TABLE records (id INTEGER PRIMARY KEY, value TEXT)")
                db.execute("INSERT INTO records VALUES (?,?)", (index, name))
            self.original_hashes[original] = sha(original)
            backup = self.backups / "original" / name
            backup.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(original)) as source, closing(sqlite3.connect(backup)) as destination:
                source.backup(destination)
            with closing(sqlite3.connect(backup)) as copied:
                logical = hashlib.sha256("\n".join(copied.iterdump()).encode()).hexdigest()
            inventory.append({"source": str(original), "backup": str(backup),
                              "counts": {"records": 1}, "integrity": "ok", "logical_sha256": logical})
        self.inventory = self.backups / "original/inventory.json"
        self.inventory.write_text(json.dumps(inventory))
        plan = self.project / "runs" / self.active / "plan.json"
        plan.write_text('{"frozen":true}')
        (plan.parent / "trades.csv").write_text("date,pnl\n2023-01-01,1\n")
        (plan.parent / "notes.md").write_text("not a machine artifact")
        market = self.project / "data/private.csv"
        market.parent.mkdir()
        market.write_text("not copied")
        self.config = self.project / "config/storage.json"
        self.config.parent.mkdir()
        self.settings = {"schema_version": 1, "project_id": "isolated-marketlab",
                         "source_root": str(self.project), "state_root": str(self.project / ".marketlab/state"),
                         "backup_root": str(self.backups), "inventory_path": str(self.inventory),
                         "active_namespace": self.active, "backup_interval_seconds": 3600}
        self.config.write_text(json.dumps(self.settings))
        self.manager = StorageManager(self.config)

    def connect(self, path=None, **kwargs):
        return connect_database(path or self.manager.queue_path, config_path=self.config, **kwargs)

    def test_default_is_fail_closed_without_explicit_migration(self):
        with self.assertRaises(StorageError):
            self.connect()
        with self.assertRaises(StorageError):
            self.manager.database_path(self.project / "runs" / self.active / "queue.sqlite3")
        self.assertFalse(self.manager.root.exists())
        self.assertEqual({path: sha(path) for path in self.original_hashes}, self.original_hashes)

    def test_migrate_preserves_all_namespaces_and_immutable_artifacts(self):
        report = self.manager.migrate()
        self.assertEqual(report["integrity"], "ok")
        self.assertEqual(len(report["databases"]), 15)
        self.assertEqual(report["artifact_count"], 3)
        self.assertEqual((self.manager.state / "plan.json").read_text(), '{"frozen":true}')
        self.assertTrue((self.manager.root / "history/artifacts" / self.active / "trades.csv").is_file())
        self.assertFalse(list(self.manager.root.rglob("notes.md")))
        self.assertFalse(list(self.manager.root.rglob("private.csv")))
        for path, old_hash in self.original_hashes.items():
            self.assertEqual(sha(path), old_hash)
            canonical = self.manager.database_path(path)
            self.assertNotEqual(path, canonical)
            with closing(self.connect(canonical, mode="ro")) as db:
                self.assertEqual(db.execute("SELECT value FROM records").fetchone()[0],
                                 path.relative_to(self.project / "runs").as_posix())
        self.assertEqual(self.manager.migrate()["databases"], report["databases"])

    def test_missing_corrupt_and_empty_managed_databases_never_create(self):
        self.manager.migrate()
        database = self.manager.queue_path
        self.assertTrue(database.resolve().is_relative_to(self.temporary))
        database.unlink()
        with self.assertRaises(StorageError):
            self.connect()
        self.assertFalse(database.exists())
        database.write_bytes(b"not sqlite")
        with self.assertRaises(StorageError):
            self.connect()
        database.write_bytes(b"")
        with self.assertRaisesRegex(StorageError, "required tables"):
            self.connect()

    def test_missing_manifest_does_not_fall_back_to_original(self):
        self.manager.migrate()
        manifest = self.manager.manifest_path
        self.assertTrue(manifest.resolve().is_relative_to(self.temporary))
        manifest.unlink()
        legacy = self.project / "runs" / self.active / "queue.sqlite3"
        with self.assertRaises(StorageError):
            self.connect(legacy)
        with self.assertRaisesRegex(StorageError, "without a valid manifest"):
            self.manager.migrate()
        self.assertEqual(sha(legacy), self.original_hashes[legacy])

    def test_cwd_worktree_and_removed_runs_do_not_change_alias(self):
        self.manager.migrate()
        worktree = self.temporary / "other-worktree"
        (worktree / "config").mkdir(parents=True)
        (worktree / "config/storage.json").write_text(self.config.read_text())
        legacy = self.project / "runs" / self.active / "queue.sqlite3"
        alternate = worktree / "runs" / self.active / "queue.sqlite3"
        self.assertEqual(self.manager.database_path(legacy), self.manager.queue_path)
        self.assertEqual(self.manager.database_path(alternate), self.manager.queue_path)
        original_runs = self.project / "runs"
        self.assertTrue(original_runs.resolve().is_relative_to(self.temporary))
        original_runs.rename(self.project / "runs-offline")
        self.assertEqual(self.manager.database_path(legacy), self.manager.queue_path)
        previous = Path.cwd()
        try:
            os.chdir(worktree)
            with patch("marketlab.storage.DEFAULT_CONFIG", worktree / "config/storage.json"):
                self.assertEqual(StorageManager().state, self.manager.state)
                self.assertEqual(database_path(Path("runs") / self.active / "queue.sqlite3"), self.manager.queue_path)
        finally:
            os.chdir(previous)

    def test_explicit_temporary_paths_are_unchanged_and_create_only_explicitly(self):
        temporary_db = self.temporary / "fixture.sqlite3"
        self.assertEqual(self.manager.database_path(temporary_db), temporary_db)
        with closing(self.connect(temporary_db)) as db, db:
            db.execute("CREATE TABLE test (id)")
        self.assertTrue(temporary_db.is_file())
        self.assertFalse(self.manager.root.exists())

    def test_commit_and_autocommit_close_verify_and_periodically_backup(self):
        self.manager.migrate()
        with closing(self.connect()) as db:
            db.execute("INSERT INTO records VALUES (100,'transaction')")
            db.commit()
            self.assertEqual(db.execute("PRAGMA journal_mode").fetchone()[0], "wal")
            self.assertEqual(db.execute("PRAGMA synchronous").fetchone()[0], 2)
        periodic = list(self.backups.glob("*/inventory.json"))
        self.assertEqual(len(periodic), 2)  # Initial source inventory and first write backup.
        with closing(self.connect(mode="ro")) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM records").fetchone()[0], 2)
        self.assertEqual(list(self.backups.glob("*/inventory.json")), periodic)
        marker = self.manager._backup_marker(self.manager.queue_path)
        marker.write_text('{"at":0}')
        connection = self.connect(isolation_level=None)
        connection.execute("INSERT INTO records VALUES (101,'autocommit')")
        connection.close()
        connection.close()
        self.assertEqual(len(list(self.backups.glob("*/inventory.json"))), 3)
        with closing(self.connect(mode="ro")) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM records").fetchone()[0], 3)
        self.assertEqual({path: sha(path) for path in self.original_hashes}, self.original_hashes)

    def test_forced_backup_uses_all_fifteen_databases_and_independent_open(self):
        self.manager.migrate()
        report = self.manager.backup()
        self.assertEqual(len(report["databases"]), 15)
        for record in report["databases"]:
            with closing(sqlite3.connect(record["backup"])) as db:
                self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                self.assertEqual(db.execute("SELECT COUNT(*) FROM records").fetchone()[0], 1)
        self.assertEqual({path: sha(path) for path in self.original_hashes}, self.original_hashes)

    def test_frozen_artifact_modification_is_detected(self):
        self.manager.migrate()
        frozen = self.manager.root / "history/artifacts" / self.active / "plan.json"
        frozen.write_text("changed")
        with self.assertRaisesRegex(StorageError, "artifact missing or changed"):
            self.manager.verify()

    def test_historical_namespace_artifacts_follow_database_and_controls_remain_mutable(self):
        namespace = self.project / "runs/history-0"
        (namespace / "plan.json").write_text('{"historical_frozen":true}')
        (namespace / "last_run.json").write_text('{"status":"previous"}')
        self.manager.migrate()
        persistent = self.manager.database_path(namespace / "queue.sqlite3").parent
        self.assertEqual((persistent / "plan.json").read_text(), '{"historical_frozen":true}')
        self.assertEqual((persistent / "last_run.json").read_text(), '{"status":"previous"}')
        (persistent / "last_run.json").write_text('{"status":"new"}')
        self.assertEqual(self.manager.verify()["integrity"], "ok")
        (persistent / "plan.json").write_text("changed")
        with self.assertRaisesRegex(StorageError, "artifact missing or changed"):
            self.manager.verify()

    def test_same_count_snapshot_tampering_is_detected_by_logical_hash(self):
        record = json.loads(self.inventory.read_text())[0]
        with closing(sqlite3.connect(record["backup"])) as db, db:
            db.execute("UPDATE records SET value='tampered'")
        with self.assertRaisesRegex(StorageError, "differs from verified inventory"):
            self.manager.migrate()
        self.assertFalse(self.manager.manifest_path.exists())

    def test_incomplete_manifest_fails_closed_and_never_reinitializes(self):
        self.manager.migrate()
        manifest = json.loads(self.manager.manifest_path.read_text())
        for key in ("artifacts", "databases", "project_id", "state_root", "created_at"):
            incomplete = {name: value for name, value in manifest.items() if name != key}
            self.manager.manifest_path.write_text(json.dumps(incomplete))
            with self.assertRaises(StorageError):
                self.connect()
        self.manager.manifest_path.write_text(json.dumps(manifest))
        self.assertEqual(self.manager.verify()["integrity"], "ok")

    def test_storage_and_backups_may_not_overlap_sources_or_each_other(self):
        for replacement in (str(self.project / "runs/state"), str(self.backups / "state"), str(self.project)):
            self.config.write_text(json.dumps({**self.settings, "state_root": replacement}))
            with self.assertRaisesRegex(StorageError, "overlap"):
                StorageManager(self.config)

    def test_persistent_symlink_escape_is_not_treated_as_an_explicit_fixture(self):
        self.manager.migrate()
        outside = self.temporary / "external.sqlite3"
        with closing(sqlite3.connect(outside)) as db, db:
            db.execute("CREATE TABLE private (value)")
        database = self.manager.queue_path
        self.assertTrue(database.resolve().is_relative_to(self.temporary))
        database.unlink()
        database.symlink_to(outside)
        before = sha(outside)
        with self.assertRaisesRegex(StorageError, "symlink escapes"):
            self.connect()
        self.assertEqual(sha(outside), before)

    def test_historical_row_loss_fails_verify_connect_and_backup(self):
        self.manager.migrate()
        with closing(sqlite3.connect(self.manager.queue_path)) as db, db:
            db.execute("DELETE FROM records")
        for operation in (self.manager.verify, self.connect, self.manager.backup):
            with self.assertRaisesRegex(StorageError, "lost historical rows"):
                operation()
        self.assertEqual({path: sha(path) for path in self.original_hashes}, self.original_hashes)

    def test_resolved_symlink_into_original_history_is_redirected_never_written(self):
        self.manager.migrate()
        original = self.project / "runs" / self.active / "queue.sqlite3"
        alias = self.temporary / "indirect.sqlite3"
        alias.symlink_to(original)
        self.assertEqual(self.manager.database_path(alias), self.manager.queue_path)
        with closing(self.connect(alias)) as db, db:
            db.execute("INSERT INTO records VALUES (100,'canonical-only')")
        self.assertEqual(sha(original), self.original_hashes[original])
        with closing(self.connect(mode="ro")) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM records").fetchone()[0], 2)

    def test_unmapped_project_runs_are_rejected_but_temporary_runs_are_explicit(self):
        self.manager.migrate()
        original = self.project / "runs/new-history.sqlite3"
        alias = self.temporary / "unknown-alias.sqlite3"
        alias.symlink_to(original)
        for path in (original, alias):
            with self.assertRaisesRegex(StorageError, "not in the migration manifest"):
                self.connect(path)
        self.assertFalse(original.exists())
        temporary = self.temporary / "fixture/runs/test.sqlite3"
        temporary.parent.mkdir(parents=True)
        with closing(self.connect(temporary)) as db, db:
            db.execute("CREATE TABLE fixture (id)")
        self.assertTrue(temporary.is_file())

    def test_new_run_archives_use_existing_durable_queue_without_creating_runs_database(self):
        self.manager.migrate()
        archive = self.project / 'runs/new-archive/tasks.sqlite3'
        self.assertEqual(archive_database_path(archive, config_path=self.config), self.manager.queue_path)
        self.assertFalse(archive.exists())
        fixture = self.temporary / 'fixture/tasks.sqlite3'
        self.assertEqual(archive_database_path(fixture, config_path=self.config), fixture)
        self.assertFalse(fixture.exists())
        archive.parent.mkdir(parents=True)
        with closing(sqlite3.connect(archive)) as db, db:
            db.execute('CREATE TABLE unknown_history (id)')
        with self.assertRaisesRegex(StorageError, 'not in the migration manifest'):
            archive_database_path(archive, config_path=self.config)
        original = self.project / 'runs' / self.active / 'queue.sqlite3'
        self.assertEqual(archive_database_path(original, config_path=self.config), self.manager.queue_path)

    def test_relative_configuration_paths_rejected(self):
        self.settings["state_root"] = "relative-state"
        self.config.write_text(json.dumps(self.settings))
        with self.assertRaisesRegex(StorageError, "absolute"):
            StorageManager(self.config)


if __name__ == "__main__":
    unittest.main()
