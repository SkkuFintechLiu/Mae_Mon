"""Append-only, queryable local research records with an idempotent task key."""
from __future__ import annotations

from contextlib import contextmanager
import json
from pathlib import Path
from .storage import connect_database, database_path


class ResearchMemory:
    def __init__(self, path: str | Path):
        self.path = database_path(path)
        if not self.path.parent.exists():
            self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("CREATE TABLE IF NOT EXISTS research (task_id TEXT PRIMARY KEY, kind TEXT NOT NULL, record TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)")
            db.execute("CREATE TABLE IF NOT EXISTS knowledge (category TEXT NOT NULL, signature TEXT NOT NULL, entry TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(category, signature))")

    @contextmanager
    def _connect(self):
        db = connect_database(self.path, timeout=10)
        try:
            with db:
                yield db
        finally:
            db.close()

    def save(self, task_id: str, kind: str, record: dict) -> None:
        required = {"data_version", "source", "hypothesis", "design", "parameters", "result",
                    "independent_evaluation", "failure_reason", "recommendations", "code_fingerprints",
                    "data_fingerprints", "permission"}
        if not isinstance(record, dict) or required - record.keys():
            raise ValueError("incomplete research memory record")
        serialized = json.dumps(record, ensure_ascii=False, sort_keys=True, allow_nan=False)
        with self._connect() as db:
            prior = db.execute("SELECT kind,record FROM research WHERE task_id=?", (task_id,)).fetchone()
            if prior and prior != (kind, serialized):
                raise ValueError("immutable research record already exists")
            if not prior:
                db.execute("INSERT INTO research(task_id,kind,record) VALUES (?,?,?)", (task_id, kind, serialized))

    def history(self) -> list[dict]:
        with self._connect() as db:
            rows = db.execute("SELECT task_id,kind,record,created_at FROM research ORDER BY created_at, rowid").fetchall()
        return [{"task_id": task_id, "kind": kind, "created_at": created_at, **json.loads(record)}
                for task_id, kind, record, created_at in rows]

    def remember(self, category: str, signature: str, entry: dict) -> bool:
        """Retain theory, experiment experience or strategy insight once per direction."""
        if category not in {"theory", "experience", "strategy"} or not isinstance(signature, str) or not signature:
            raise ValueError("knowledge requires category and signature")
        if not isinstance(entry, dict) or not {"source", "claim", "status"} <= entry.keys():
            raise ValueError("knowledge requires source, claim and epistemic status")
        body = json.dumps(entry, ensure_ascii=False, sort_keys=True, allow_nan=False)
        with self._connect() as db:
            prior = db.execute("SELECT entry FROM knowledge WHERE category=? AND signature=?",
                               (category, signature)).fetchone()
            if prior and prior[0] != body:
                raise ValueError("same knowledge signature has conflicting evidence; use a versioned signature")
            if prior:
                return False
            db.execute("INSERT INTO knowledge(category,signature,entry) VALUES (?,?,?)", (category, signature, body))
        return True

    def recall(self, category: str | None = None) -> list[dict]:
        if category is not None and category not in {"theory", "experience", "strategy"}:
            raise ValueError("unknown knowledge category")
        with self._connect() as db:
            rows = db.execute("SELECT category,signature,entry,created_at FROM knowledge WHERE (? IS NULL OR category=?) ORDER BY created_at,rowid",
                              (category, category)).fetchall()
        return [{"category": kind, "signature": signature, "created_at": created_at, **json.loads(entry)}
                for kind, signature, entry, created_at in rows]
