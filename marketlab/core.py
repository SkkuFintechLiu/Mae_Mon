"""Small durable task coordinator; agent execution is supplied by an external adapter."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
import time
import uuid
from pathlib import Path
from typing import Any

from .storage import StorageManager, connect_database, database_path

ACTIVE_PHASE = "LEARNING_ONLY"
ROLES = {"A0", "A1", "A2", "A3", "A4", "A5", "A6", "A7", "A8", "A9", "A10", "A11", "X1"}
LEARNING_TASKS = {"study", "learning", "fact_check", "event_analysis", "review", "archive", "followup", "documentation"}


class TaskError(ValueError):
    pass


class TaskStore:
    def __init__(self, path: str | Path | None = None, *, authorization_id: str | None = None) -> None:
        self.path = str(StorageManager().queue_path if path is None else database_path(path))
        # Local trusted-operator boundary, not a network authentication mechanism.
        self.authorization_id = authorization_id
        with closing(self._connect()) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS tasks (
                    id TEXT PRIMARY KEY, role TEXT NOT NULL, phase TEXT NOT NULL,
                    kind TEXT NOT NULL, payload TEXT NOT NULL, status TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL UNIQUE, worker TEXT, lease_until REAL,
                    checkpoint TEXT, created_at REAL NOT NULL, updated_at REAL NOT NULL,
                    lease_token TEXT, depends_on TEXT NOT NULL DEFAULT '[]',
                    attempts INTEGER NOT NULL DEFAULT 0, max_attempts INTEGER,
                    timeout_seconds INTEGER
                );
                CREATE INDEX IF NOT EXISTS tasks_ready ON tasks(status, created_at);
                CREATE TABLE IF NOT EXISTS artifacts (
                    id TEXT PRIMARY KEY, task_id TEXT NOT NULL UNIQUE REFERENCES tasks(id),
                    name TEXT NOT NULL, body TEXT NOT NULL, sha256 TEXT NOT NULL,
                    created_at REAL NOT NULL
                );
            """)
            db.execute("BEGIN IMMEDIATE")
            columns = {row["name"] for row in db.execute("PRAGMA table_info(tasks)")}
            for name, definition in {
                "lease_token": "TEXT", "depends_on": "TEXT NOT NULL DEFAULT '[]'",
                "attempts": "INTEGER NOT NULL DEFAULT 0", "max_attempts": "INTEGER",
                "timeout_seconds": "INTEGER",
            }.items():
                if name not in columns:
                    db.execute(f"ALTER TABLE tasks ADD COLUMN {name} {definition}")
            db.commit()

    def _connect(self) -> sqlite3.Connection:
        db = connect_database(self.path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        return db

    def submit(self, role: str, kind: str, payload: dict[str, Any], *,
               idempotency_key: str, phase: str = ACTIVE_PHASE,
               depends_on: list[str] | None = None, max_attempts: int | None = None,
               timeout_seconds: int | None = None) -> dict[str, Any]:
        if role not in ROLES:
            raise TaskError(f"unknown role: {role}")
        validation = phase == "VALIDATION" and self.authorization_id == "user-2026-10-19-backtest"
        if phase != ACTIVE_PHASE and not validation:
            raise TaskError("phase requires explicit user authorization; PAPER/LIVE remain disabled")
        allowed = LEARNING_TASKS | ({"backtest", "result_review"} if validation else set())
        if kind not in allowed:
            raise TaskError(f"task type is not enabled in {phase}: {kind}")
        if not isinstance(payload, dict):
            raise TaskError("payload must be an object")
        if not isinstance(idempotency_key, str) or not idempotency_key.strip():
            raise TaskError("idempotency_key is required")
        if (depends_on is not None and (type(depends_on) is not list
                or any(type(item) is not str or not item for item in depends_on)
                or len(set(depends_on)) != len(depends_on))):
            raise TaskError("depends_on must contain unique existing task IDs")
        if max_attempts is not None and (type(max_attempts) is not int or not 1 <= max_attempts <= 5):
            raise TaskError("max_attempts must be an integer from 1 to 5")
        if timeout_seconds is not None and (type(timeout_seconds) is not int or not 1 <= timeout_seconds <= 3600):
            raise TaskError("timeout_seconds must be an integer from 1 to 3600")
        dependency_json = json.dumps(depends_on or [])
        payload_json = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        now = time.time()
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT * FROM tasks WHERE idempotency_key=?", (idempotency_key,)).fetchone()
            if existing:
                same_request = (existing["role"] == role and existing["phase"] == phase
                                and existing["kind"] == kind and existing["payload"] == payload_json
                                and existing["depends_on"] == dependency_json
                                and existing["max_attempts"] == max_attempts
                                and existing["timeout_seconds"] == timeout_seconds)
                if not same_request:
                    db.rollback()
                    raise TaskError("idempotency_key already belongs to a different request")
                db.commit()
                return dict(existing)
            for parent_id in depends_on or []:
                parent = db.execute("SELECT phase FROM tasks WHERE id=?", (parent_id,)).fetchone()
                if parent is None or parent["phase"] != phase:
                    db.rollback()
                    raise TaskError("dependency must be an existing task in the same phase")
            task_id = str(uuid.uuid4())
            db.execute("INSERT INTO tasks (id, role, phase, kind, payload, status, idempotency_key, worker, lease_until, checkpoint, created_at, updated_at, depends_on, max_attempts, timeout_seconds) VALUES (?, ?, ?, ?, ?, 'ready', ?, NULL, NULL, NULL, ?, ?, ?, ?, ?)",
                       (task_id, role, phase, kind, payload_json, idempotency_key, now, now,
                        dependency_json, max_attempts, timeout_seconds))
            row = dict(db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone())
            db.commit()
            return row

    def claim(self, worker: str, lease_seconds: int = 300, *, role: str | None = None, kinds: list[str] | None = None, task_id: str | None = None) -> dict[str, Any] | None:
        if task_id is not None and (not isinstance(task_id, str) or not task_id.strip()):
            raise TaskError("task_id must be a nonempty string")
        if not worker.strip() or lease_seconds < 1:
            raise TaskError("worker and positive lease_seconds are required")
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            now = time.time()
            query = "SELECT * FROM tasks WHERE (status='ready' OR (status='running' AND lease_until < ?)) AND (? IS NULL OR role=?)"
            params: list[Any] = [now, role, role]
            if task_id is not None:
                query += " AND id=?"
                params.append(task_id)
            if kinds is not None:
                if not kinds:
                    db.commit()
                    return None
                query += " AND kind IN (" + ",".join("?" for _ in kinds) + ")"
                params.extend(kinds)
            row = None
            for candidate in db.execute(query + " ORDER BY created_at, id", params).fetchall():
                if candidate["max_attempts"] is not None and candidate["attempts"] >= candidate["max_attempts"]:
                    db.execute("UPDATE tasks SET status='failed', lease_until=NULL, lease_token=NULL, updated_at=? WHERE id=?",
                               (now, candidate["id"]))
                    continue
                parents = json.loads(candidate["depends_on"])
                states = [db.execute("SELECT status FROM tasks WHERE id=?", (parent,)).fetchone()
                          for parent in parents]
                if any(parent is None or parent["status"] in {"failed", "blocked"} for parent in states):
                    db.execute("UPDATE tasks SET status='blocked', updated_at=? WHERE id=?", (now, candidate["id"]))
                    continue
                if all(parent["status"] == "completed" for parent in states):
                    row = candidate
                    break
            if row is None:
                db.commit()
                return None
            actual_lease = min(lease_seconds, row["timeout_seconds"] + 30 if row["timeout_seconds"] else lease_seconds)
            db.execute("UPDATE tasks SET status='running', worker=?, lease_until=?, lease_token=?, attempts=attempts+1, updated_at=? WHERE id=?",
                       (worker, now + actual_lease, uuid.uuid4().hex, now, row["id"]))
            claimed = dict(db.execute("SELECT * FROM tasks WHERE id=?", (row["id"],)).fetchone())
            db.commit()
            return claimed

    def checkpoint(self, task_id: str, worker: str, value: dict[str, Any], *, lease_token: str) -> None:
        if not isinstance(lease_token, str) or not lease_token.strip():
            raise TaskError("lease_token is required")
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            now = time.time()
            result = db.execute("UPDATE tasks SET checkpoint=?, updated_at=? WHERE id=? AND status='running' AND worker=? AND lease_token=? AND lease_until >= ?",
                                (json.dumps(value, ensure_ascii=False), now, task_id, worker, lease_token, now))
            if result.rowcount != 1:
                db.rollback()
                raise TaskError("task lease token mismatch, not owned by worker or lease expired")
            db.commit()

    def fail(self, task_id: str, worker: str, *, lease_token: str,
             retryable: bool = False) -> str:
        """Release a fenced attempt; only explicitly retryable work may requeue."""
        if type(retryable) is not bool or not isinstance(lease_token, str) or not lease_token.strip():
            raise TaskError("valid lease token and retryable flag are required")
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            now = time.time()
            task = db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
            if (task is None or task["status"] != "running" or task["worker"] != worker
                    or task["lease_token"] != lease_token or task["lease_until"] < now):
                db.rollback()
                raise TaskError("task lease token mismatch, not owned by worker or lease expired")
            status = ("ready" if retryable and task["max_attempts"] is not None
                      and task["attempts"] < task["max_attempts"] else "failed")
            db.execute("UPDATE tasks SET status=?, lease_until=NULL, lease_token=NULL, updated_at=? WHERE id=?",
                       (status, now, task_id))
            db.commit()
            return status

    def pause(self, task_id: str, worker: str, value: dict[str, Any], *, lease_token: str) -> None:
        self.checkpoint(task_id, worker, value, lease_token=lease_token)
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            now = time.time()
            updated = db.execute("UPDATE tasks SET status='paused', lease_until=NULL, lease_token=NULL, updated_at=? WHERE id=? AND status='running' AND worker=? AND lease_token=? AND lease_until>=?",
                                 (now, task_id, worker, lease_token, now))
            if updated.rowcount != 1:
                db.rollback()
                raise TaskError("task lease token mismatch, not owned by worker or lease expired")
            db.commit()

    def resume(self, task_id: str) -> None:
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            task = db.execute("SELECT status, attempts, max_attempts FROM tasks WHERE id=?", (task_id,)).fetchone()
            if (task is None or task["status"] != "paused" or task["max_attempts"] is None
                    or task["attempts"] >= task["max_attempts"]):
                db.rollback()
                raise TaskError("task cannot resume without remaining attempts")
            db.execute("UPDATE tasks SET status='ready', updated_at=? WHERE id=?", (time.time(), task_id))
            db.commit()

    def complete(self, task_id: str, worker: str, name: str, body: str, *, lease_token: str) -> dict[str, str]:
        if not isinstance(lease_token, str) or not lease_token.strip():
            raise TaskError("lease_token is required")
        artifact_id = str(uuid.uuid4())
        digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            now = time.time()
            task = db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
            if (task is None or task["status"] != "running" or task["worker"] != worker
                    or task["lease_token"] != lease_token or task["lease_until"] < now):
                db.rollback()
                raise TaskError("task lease token mismatch, not owned by worker or lease expired")
            db.execute("INSERT INTO artifacts VALUES (?, ?, ?, ?, ?, ?)", (artifact_id, task_id, name, body, digest, now))
            db.execute("UPDATE tasks SET status='completed', lease_until=NULL, lease_token=NULL, updated_at=? WHERE id=?", (now, task_id))
            db.commit()
        return {"artifact_id": artifact_id, "sha256": digest}

    def list_tasks(self) -> list[dict[str, Any]]:
        with closing(self._connect()) as db:
            return [dict(row) for row in db.execute("SELECT * FROM tasks ORDER BY created_at")]

    def get_artifact(self, task_id: str) -> dict[str, Any] | None:
        with closing(self._connect()) as db:
            row = db.execute("SELECT * FROM artifacts WHERE task_id=?", (task_id,)).fetchone()
            return dict(row) if row else None
