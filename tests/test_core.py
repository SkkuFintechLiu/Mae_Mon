import contextlib
import hashlib
import io
import json
import sqlite3
import sys
from contextlib import closing
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from marketlab.cli import main
from marketlab.core import TaskError, TaskStore


class TaskStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = TaskStore(Path(self.temp.name) / "tasks.sqlite3")

    def tearDown(self):
        self.temp.cleanup()

    def test_default_queue_and_cli_use_configured_storage(self):
        with patch("marketlab.core.StorageManager", return_value=SimpleNamespace(queue_path=Path(self.store.path))):
            self.assertEqual(TaskStore().path, self.store.path)
            with patch.object(sys, "argv", ["marketlab", "list"]), contextlib.redirect_stdout(io.StringIO()) as output:
                main()
        self.assertEqual(json.loads(output.getvalue()), [])

    def test_exact_task_claim_does_not_take_unrelated_shared_queue_work(self):
        other = self.store.submit('A0', 'study', {}, idempotency_key='other')
        own = self.store.submit('A0', 'study', {}, idempotency_key='own')
        claimed = self.store.claim('archive-worker', role='A0', kinds=['study'], task_id=own['id'])
        self.assertEqual(claimed['id'], own['id'])
        self.assertEqual(next(t for t in self.store.list_tasks() if t['id'] == other['id'])['status'], 'ready')
        self.assertIsNone(self.store.claim('archive-worker', task_id='missing'))
        with self.assertRaises(TaskError):
            self.store.claim('archive-worker', task_id='')

    def test_submit_claim_checkpoint_and_artifact(self):
        task = self.store.submit("A10", "fact_check", {"event": "e-1"}, idempotency_key="e-1:A10")
        self.assertEqual(self.store.submit("A10", "fact_check", {"event": "e-1"}, idempotency_key="e-1:A10")["id"], task["id"])
        with self.assertRaises(TaskError):
            self.store.submit("A10", "fact_check", {"event": "other"}, idempotency_key="e-1:A10")
        claimed = self.store.claim("worker-1")
        self.assertEqual(claimed["id"], task["id"])
        self.store.checkpoint(task["id"], "worker-1", {"source": 2}, lease_token=claimed["lease_token"])
        artifact = self.store.complete(task["id"], "worker-1", "event-card.json", '{"ok": true}',
                                       lease_token=claimed["lease_token"])
        self.assertEqual(artifact["sha256"], hashlib.sha256('{"ok": true}'.encode()).hexdigest())
        self.assertEqual(self.store.get_artifact(task["id"])["sha256"], artifact["sha256"])
        self.assertEqual(self.store.list_tasks()[0]["status"], "completed")

    def test_learning_only_rejects_trading_and_phase_escalation(self):
        with self.assertRaises(TaskError):
            self.store.submit("A3", "backtest", {}, idempotency_key="blocked")
        with self.assertRaises(TaskError):
            self.store.submit("A3", "study", {}, idempotency_key="phase", phase="VALIDATION")

    def test_explicit_backtest_authorization_and_role_filter(self):
        authorized = TaskStore(self.store.path, authorization_id="user-2026-10-19-backtest")
        task = authorized.submit("A9", "backtest", {}, idempotency_key="bt", phase="VALIDATION")
        self.assertIsNone(authorized.claim("A1-worker", role="A1"))
        self.assertEqual(authorized.claim("A9-worker", role="A9")["id"], task["id"])
        for phase, kind in [("LIVE", "live_order"), ("PAPER", "paper_trade"), ("VALIDATION", "optimization")]:
            with self.assertRaises(TaskError):
                authorized.submit("A9", kind, {}, idempotency_key=phase, phase=phase)

    def test_only_claiming_worker_can_checkpoint(self):
        task = self.store.submit("A1", "study", {}, idempotency_key="study:1")
        claimed = self.store.claim("worker-1")
        with self.assertRaises(TaskError):
            self.store.checkpoint(task["id"], "worker-2", {}, lease_token=claimed["lease_token"])

    def test_same_worker_reclaim_fences_both_stale_writes(self):
        task = self.store.submit("A1", "study", {}, idempotency_key="fenced")
        with patch("marketlab.core.time.time", return_value=100):
            first = self.store.claim("shared-worker", lease_seconds=10)
        with patch("marketlab.core.time.time", return_value=111):
            with self.assertRaises(TaskError):
                self.store.checkpoint(task["id"], "shared-worker", {"stale": True},
                                      lease_token=first["lease_token"])
            replacement = TaskStore(self.store.path).claim("shared-worker", lease_seconds=10)
        self.assertEqual(replacement["id"], task["id"])
        self.assertNotEqual(first["lease_token"], replacement["lease_token"])
        with patch("marketlab.core.time.time", return_value=112):
            with self.assertRaises(TaskError):
                self.store.checkpoint(task["id"], "shared-worker", {"stale": True},
                                      lease_token=first["lease_token"])
            with self.assertRaises(TaskError):
                self.store.complete(task["id"], "shared-worker", "stale.json", "stale",
                                    lease_token=first["lease_token"])
            self.assertIsNone(self.store.get_artifact(task["id"]))
            self.assertIsNone(self.store.list_tasks()[0]["checkpoint"])
            self.store.checkpoint(task["id"], "shared-worker", {"fresh": True},
                                  lease_token=replacement["lease_token"])
            receipt = self.store.complete(task["id"], "shared-worker", "fresh.json", "fresh",
                                          lease_token=replacement["lease_token"])
            with self.assertRaises(TaskError):
                self.store.complete(task["id"], "shared-worker", "duplicate.json", "duplicate",
                                    lease_token=replacement["lease_token"])
        finished = self.store.list_tasks()[0]
        self.assertEqual(json.loads(finished["checkpoint"]), {"fresh": True})
        self.assertIsNone(finished["lease_token"])
        self.assertEqual(receipt["sha256"], hashlib.sha256(b"fresh").hexdigest())
        self.assertEqual(self.store.get_artifact(task["id"])["body"], "fresh")

    def test_tokens_are_mandatory_and_expired_or_wrong_tokens_fail(self):
        task = self.store.submit("A1", "study", {}, idempotency_key="required-token")
        with patch("marketlab.core.time.time", return_value=100):
            claimed = self.store.claim("worker", lease_seconds=10)
            with self.assertRaises(TypeError):
                self.store.checkpoint(task["id"], "worker", {})
            with self.assertRaises(TypeError):
                self.store.complete(task["id"], "worker", "result", "body")
            for token in (None, "", " ", "wrong-token"):
                with self.subTest(token=token), self.assertRaises(TaskError):
                    self.store.checkpoint(task["id"], "worker", {}, lease_token=token)
                with self.subTest(token=token), self.assertRaises(TaskError):
                    self.store.complete(task["id"], "worker", "result", "body", lease_token=token)
            with self.assertRaises(TaskError):
                self.store.complete(task["id"], "other-worker", "result", "body",
                                    lease_token=claimed["lease_token"])
        with patch("marketlab.core.time.time", return_value=111):
            with self.assertRaises(TaskError):
                self.store.complete(task["id"], "worker", "result", "body", lease_token=claimed["lease_token"])
        self.assertIsNone(self.store.get_artifact(task["id"]))

    def test_bounded_dependencies_and_retry_recovery(self):
        first = self.store.submit("A0", "study", {}, idempotency_key="plan",
                                  max_attempts=2, timeout_seconds=20)
        dependent = self.store.submit("A9", "study", {}, idempotency_key="code",
                                      depends_on=[first["id"]], max_attempts=2, timeout_seconds=20)
        with self.assertRaisesRegex(TaskError, "idempotency_key"):
            self.store.submit("A9", "study", {}, idempotency_key="code", max_attempts=2)
        with self.assertRaisesRegex(TaskError, "dependency"):
            self.store.submit("A9", "study", {}, idempotency_key="bad",
                              depends_on=["not-a-task"], max_attempts=2)
        with patch("marketlab.core.time.time", return_value=100):
            claimed = self.store.claim("worker", lease_seconds=300)
            self.assertEqual(claimed["id"], first["id"])
            self.assertEqual(claimed["lease_until"], 150)
            self.store.checkpoint(first["id"], "worker", {"step": "saved"},
                                  lease_token=claimed["lease_token"])
            self.assertEqual(self.store.fail(first["id"], "worker", lease_token=claimed["lease_token"],
                                             retryable=True), "ready")
            retry = self.store.claim("worker")
            self.assertEqual(retry["id"], first["id"])
            self.assertNotEqual(retry["lease_token"], claimed["lease_token"])
            self.assertEqual(json.loads(retry["checkpoint"]), {"step": "saved"})
            with self.assertRaises(TaskError):
                self.store.fail(first["id"], "worker", lease_token=claimed["lease_token"])
            self.assertEqual(self.store.fail(first["id"], "worker", lease_token=retry["lease_token"],
                                             retryable=True), "failed")
            self.assertIsNone(self.store.claim("worker"))
        child = next(task for task in self.store.list_tasks() if task["id"] == dependent["id"])
        self.assertEqual(child["status"], "blocked")

    def test_completed_parent_releases_child_and_pause_resume_preserves_checkpoint(self):
        parent = self.store.submit("A0", "study", {}, idempotency_key="parent")
        child = self.store.submit("A9", "study", {}, idempotency_key="child",
                                  depends_on=[parent["id"]], max_attempts=2)
        claimed = self.store.claim("worker")
        self.assertEqual(claimed["id"], parent["id"])
        self.assertIsNone(self.store.claim("other", role="A9"))
        self.store.complete(parent["id"], "worker", "plan.json", "{}",
                            lease_token=claimed["lease_token"])
        claimed = self.store.claim("worker", role="A9")
        self.assertEqual(claimed["id"], child["id"])
        self.store.pause(child["id"], "worker", {"step": 1}, lease_token=claimed["lease_token"])
        self.assertIsNone(self.store.claim("other", role="A9"))
        self.store.resume(child["id"])
        resumed = TaskStore(self.store.path).claim("other", role="A9")
        self.assertEqual(resumed["attempts"], 2)
        self.assertEqual(json.loads(resumed["checkpoint"]), {"step": 1})
        self.store.complete(child["id"], "other", "code.json", "{}",
                            lease_token=resumed["lease_token"])

    def test_expired_last_attempt_fails_instead_of_reclaiming_forever(self):
        task = self.store.submit("A6", "review", {}, idempotency_key="audit", max_attempts=1)
        with patch("marketlab.core.time.time", return_value=100):
            self.assertEqual(self.store.claim("worker", lease_seconds=1)["id"], task["id"])
        with patch("marketlab.core.time.time", return_value=102):
            self.assertIsNone(TaskStore(self.store.path).claim("worker"))
        self.assertEqual(self.store.list_tasks()[0]["status"], "failed")

    def test_cli_exposes_bounded_dependency_and_pause_resume(self):
        parent = self.store.submit("A0", "study", {}, idempotency_key="cli-parent")
        output = io.StringIO()
        with patch.object(sys, "argv", ["marketlab", "--db", self.store.path, "submit",
                                        "--role", "A9", "--kind", "study", "--key", "cli-child",
                                        "--depends-on", parent["id"], "--max-attempts", "2", "--timeout", "15"]), \
                contextlib.redirect_stdout(output):
            main()
        child = json.loads(output.getvalue())
        self.assertEqual(json.loads(child["depends_on"]), [parent["id"]])
        self.assertEqual((child["max_attempts"], child["timeout_seconds"]), (2, 15))
        claimed = self.store.claim("worker")
        self.store.complete(parent["id"], "worker", "parent.json", "{}", lease_token=claimed["lease_token"])
        claimed = self.store.claim("worker")
        with patch.object(sys, "argv", ["marketlab", "--db", self.store.path, "pause-task",
                                        "--task-id", child["id"], "--worker", "worker",
                                        "--lease-token", claimed["lease_token"], "--checkpoint", '{"step":1}']), \
                contextlib.redirect_stdout(io.StringIO()):
            main()
        with patch.object(sys, "argv", ["marketlab", "--db", self.store.path, "resume-task",
                                        "--task-id", child["id"]]), contextlib.redirect_stdout(io.StringIO()):
            main()
        self.assertEqual(self.store.list_tasks()[-1]["status"], "ready")

    def test_legacy_database_migration_preserves_archive_and_reclaims_old_lease(self):
        path = Path(self.temp.name) / "legacy.sqlite3"
        body = '{"archived": true}'
        digest = hashlib.sha256(body.encode()).hexdigest()
        with closing(sqlite3.connect(path)) as db:
            db.executescript("""
                CREATE TABLE tasks (
                    id TEXT PRIMARY KEY, role TEXT NOT NULL, phase TEXT NOT NULL,
                    kind TEXT NOT NULL, payload TEXT NOT NULL, status TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL UNIQUE, worker TEXT, lease_until REAL,
                    checkpoint TEXT, created_at REAL NOT NULL, updated_at REAL NOT NULL
                );
                CREATE TABLE artifacts (
                    id TEXT PRIMARY KEY, task_id TEXT NOT NULL UNIQUE REFERENCES tasks(id),
                    name TEXT NOT NULL, body TEXT NOT NULL, sha256 TEXT NOT NULL,
                    created_at REAL NOT NULL
                );
            """)
            db.execute("INSERT INTO tasks VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                       ("archived", "A1", "LEARNING_ONLY", "study", "{}", "completed", "old-done",
                        "old-worker", None, '{"saved": true}', 1, 2))
            db.execute("INSERT INTO tasks VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                       ("running", "A1", "LEARNING_ONLY", "study", "{}", "running", "old-running",
                        "old-worker", 10, None, 3, 4))
            db.execute("INSERT INTO artifacts VALUES (?, ?, ?, ?, ?, ?)",
                       ("receipt", "archived", "archive.json", body, digest, 2))
            db.commit()
            db.row_factory = sqlite3.Row
            original = dict(db.execute("SELECT * FROM tasks WHERE id='archived'").fetchone())
            archived = dict(db.execute("SELECT * FROM artifacts").fetchone())
        migrated = TaskStore(path)
        TaskStore(path)
        old = next(t for t in migrated.list_tasks() if t["id"] == "archived")
        self.assertEqual({k: old[k] for k in original}, original)
        self.assertIsNone(old["lease_token"])
        self.assertEqual(migrated.get_artifact("archived"), archived)
        running = next(t for t in migrated.list_tasks() if t["id"] == "running")
        self.assertEqual(running["lease_until"], 10)
        with patch("marketlab.core.time.time", return_value=9):
            self.assertIsNone(migrated.claim("old-worker"))
            with self.assertRaises(TaskError):
                migrated.complete("running", "old-worker", "result", "body", lease_token=None)
        with patch("marketlab.core.time.time", return_value=11):
            claimed = migrated.claim("old-worker")
            self.assertEqual(claimed["id"], "running")
            self.assertTrue(claimed["lease_token"])
            migrated.checkpoint("running", "old-worker", {}, lease_token=claimed["lease_token"])
            migrated.complete("running", "old-worker", "new.json", "new", lease_token=claimed["lease_token"])
        self.assertEqual(migrated.get_artifact("archived"), archived)
        self.assertEqual(migrated.submit("A1", "study", {}, idempotency_key="new")["status"], "ready")


if __name__ == "__main__":
    unittest.main()
