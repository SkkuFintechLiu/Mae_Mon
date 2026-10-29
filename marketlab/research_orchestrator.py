"""Durable local research queue. Handlers and permission checks live outside this module."""
from __future__ import annotations

import json
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from .storage import connect_database, database_path

from .execution_contract import (ContractError, OperationBlocked, default_contract, digest,
                                 execution_deadline, validate_contract, verify_result)


class OrchestrationError(ValueError):
    pass


class ResearchOrchestrator:
    """SQLite tasks with fenced leases and append-only transition events.

    Each task name is arbitrary research work, not permission to run that work.
    The caller must authorize a handler before passing it to run_next.
    """

    def __init__(self, path: str | Path):
        self.path = str(database_path(path))
        with self._db() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS research_tasks (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, payload TEXT NOT NULL,
                    idempotency_key TEXT UNIQUE NOT NULL, depends_on TEXT NOT NULL,
                    priority INTEGER NOT NULL, status TEXT NOT NULL, attempts INTEGER NOT NULL,
                    max_attempts INTEGER NOT NULL, lease_until REAL, worker TEXT, token TEXT,
                    checkpoint TEXT, result TEXT, error TEXT,
                    created_at REAL NOT NULL, updated_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS research_ready ON research_tasks(status, priority DESC, created_at);
                CREATE TABLE IF NOT EXISTS research_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL REFERENCES research_tasks(id),
                    at REAL NOT NULL, action TEXT NOT NULL, detail TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS execution_blockers (
                    root_id TEXT PRIMARY KEY, object TEXT NOT NULL, reason_code TEXT NOT NULL,
                    reason TEXT NOT NULL, original_exception TEXT NOT NULL,
                    attempted TEXT NOT NULL, independent_tasks TEXT NOT NULL,
                    retry_when TEXT NOT NULL, context TEXT NOT NULL,
                    resolved INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL, updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS execution_effects (
                    task_id TEXT NOT NULL REFERENCES research_tasks(id), effect_key TEXT NOT NULL,
                    state TEXT NOT NULL, result TEXT, updated_at REAL NOT NULL,
                    PRIMARY KEY(task_id,effect_key)
                );
                CREATE TABLE IF NOT EXISTS execution_evidence (
                    evidence_id TEXT PRIMARY KEY, record TEXT NOT NULL, created_at REAL NOT NULL
                );
            ''')
            existing = {row['name'] for row in db.execute('PRAGMA table_info(research_tasks)')}
            for column in ('execution_contract', 'execution_state', 'verification', 'blocker_id'):
                if column not in existing:
                    db.execute(f'ALTER TABLE research_tasks ADD COLUMN {column} TEXT')

    @contextmanager
    def _db(self):
        db = connect_database(self.path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        try:
            yield db
        finally:
            db.close()

    @staticmethod
    def _json(value):
        try:
            return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise OrchestrationError('value must be finite JSON') from exc

    @staticmethod
    def _row(row):
        if row is None:
            return None
        item = dict(row)
        for key in ('payload', 'depends_on', 'checkpoint', 'result', 'execution_contract', 'verification'):
            item[key] = json.loads(item[key]) if item[key] is not None else None
        return item

    def _event(self, db, task_id, action, detail=None):
        db.execute('INSERT INTO research_events(task_id,at,action,detail) VALUES(?,?,?,?)',
                   (task_id, time.time(), action, self._json(detail or {})))

    def submit(self, name: str, payload: dict, *, key: str, depends_on=(),
               priority: int = 0, max_attempts: int = 3, contract: dict | None = None,
               retry_safe: bool = False) -> dict:
        if (not isinstance(name, str) or not name.strip() or not isinstance(key, str) or not key.strip()
                or type(payload) is not dict or type(priority) is not int
                or type(max_attempts) is not int or not 1 <= max_attempts <= 5
                or not isinstance(depends_on, (list, tuple))
                or any(not isinstance(parent, str) or not parent for parent in depends_on)
                or len(set(depends_on)) != len(depends_on)):
            raise OrchestrationError('invalid task name, payload, key, dependencies, priority or retry bound')
        explicit = contract is not None
        if type(retry_safe) is not bool:
            raise OrchestrationError('retry_safe must be an explicit boolean')
        frozen_contract = validate_contract(contract if explicit else {
            **default_contract(name, payload, self.path, max_attempts), 'retry_safe': retry_safe})
        if explicit and frozen_contract.get('verification_mode') == 'handler_return':
            raise OrchestrationError('explicit contracts require operation-specific verification')
        body, parents = self._json(payload), self._json(list(depends_on))
        contract_body = self._json(frozen_contract)
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            old = db.execute('SELECT * FROM research_tasks WHERE idempotency_key=?', (key,)).fetchone()
            if old:
                if (old['name'], old['payload'], old['depends_on'], old['priority'], old['max_attempts']) != (
                        name, body, parents, priority, max_attempts):
                    raise OrchestrationError('idempotency key already belongs to another task')
                if old['execution_contract'] is not None and old['execution_contract'] != contract_body:
                    raise OrchestrationError('idempotency key already belongs to another execution contract')
                if explicit and old['execution_contract'] is None:
                    raise OrchestrationError('legacy task has no verified execution contract; use a new task identity')
                db.commit()
                return self._row(old)
            for parent in depends_on:
                if not db.execute('SELECT 1 FROM research_tasks WHERE id=?', (parent,)).fetchone():
                    raise OrchestrationError('dependency must already exist')
            now, task_id = time.time(), uuid.uuid4().hex
            db.execute('''INSERT INTO research_tasks
                       (id,name,payload,idempotency_key,depends_on,priority,status,attempts,max_attempts,created_at,updated_at)
                       VALUES(?,?,?,?,?,?,'ready',0,?,?,?)''',
                       (task_id, name, body, key, parents, priority, max_attempts, now, now))
            db.execute('UPDATE research_tasks SET execution_contract=?,execution_state=? WHERE id=?',
                       (contract_body, 'WAITING_DEPENDENCY' if depends_on else 'READY', task_id))
            self._event(db, task_id, 'created', {'depends_on': list(depends_on), 'priority': priority})
            row = db.execute('SELECT * FROM research_tasks WHERE id=?', (task_id,)).fetchone()
            db.commit()
            return self._row(row)

    def create(self, kind: str, payload: dict, *, depends_on=(), max_attempts: int = 2,
               priority: int = 0, key: str | None = None, contract: dict | None = None,
               retry_safe: bool = False) -> dict:
        return self.submit(kind, payload, key=uuid.uuid4().hex if key is None else key,
                           depends_on=depends_on, max_attempts=max_attempts, priority=priority,
                           contract=contract, retry_safe=retry_safe)

    def _refresh(self, db):
        now = time.time()
        expired = db.execute("SELECT * FROM research_tasks WHERE status='running' AND lease_until<?", (now,)).fetchall()
        for task in expired:
            contract = json.loads(task['execution_contract']) if task['execution_contract'] else {}
            uncertain = db.execute("SELECT 1 FROM execution_effects WHERE task_id=? AND state='prepared'",
                                   (task['id'],)).fetchone()
            if uncertain or not contract.get('retry_safe', False):
                self._block_row(db, task['id'], OperationBlocked(
                    'interrupted_effect_requires_reconciliation', 'Interrupted execution may have side effects',
                    state='FAILED_TECHNICAL', target=task['name'], context=task['token'] or '',
                    retry_when='reconcile the prepared effect before resuming'))
            else:
                status = 'ready' if task['attempts'] < task['max_attempts'] else 'failed'
                db.execute('''UPDATE research_tasks SET status=?,execution_state=?,worker=NULL,token=NULL,lease_until=NULL,
                           updated_at=? WHERE id=?''', (status, 'READY' if status == 'ready' else 'FAILED_TECHNICAL', now, task['id']))
                self._event(db, task['id'], 'lease_expired', {'next_status': status})
        tasks = db.execute("SELECT * FROM research_tasks WHERE status='ready' OR (status='blocked' AND execution_state='WAITING_DEPENDENCY')").fetchall()
        for task in tasks:
            parents = json.loads(task['depends_on'])
            if not parents:
                continue
            states = []
            for parent in parents:
                parent_row = db.execute('SELECT status,execution_state FROM research_tasks WHERE id=?', (parent,)).fetchone()
                states.append(parent_row['status'] if parent_row['status'] != 'completed' or
                              parent_row['execution_state'] == 'COMPLETED_VERIFIED' else 'blocked')
            if all(state == 'completed' for state in states):
                db.execute("UPDATE research_tasks SET status='ready',execution_state='READY',updated_at=? WHERE id=?",
                           (now, task['id']))
            elif any(state in ('failed', 'blocked') for state in states) and task['status'] == 'ready':
                self._block_row(db, task['id'], OperationBlocked(
                    'dependency_not_complete', 'Dependency is not complete', state='WAITING_DEPENDENCY',
                    target=parents, context=digest(states), retry_when='dependencies complete'))
            else:
                db.execute("UPDATE research_tasks SET execution_state='WAITING_DEPENDENCY' WHERE id=?", (task['id'],))

    def ready(self) -> list[dict]:
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            self._refresh(db)
            tasks = db.execute("SELECT * FROM research_tasks WHERE status='ready' ORDER BY priority DESC,created_at,id").fetchall()
            available = []
            for task in tasks:
                if all(self._dependency_complete(db, parent) for parent in json.loads(task['depends_on'])):
                    available.append(self._row(task))
            db.commit()
            return available

    def next_ready(self) -> list[dict]:
        return self.ready()

    def list_tasks(self) -> list[dict]:
        with self._db() as db:
            return [self._row(row) for row in db.execute('SELECT * FROM research_tasks ORDER BY created_at,id')]

    def claim(self, task_id: str, worker: str, *, lease_seconds: int = 300) -> dict:
        if (not isinstance(worker, str) or not worker.strip() or type(lease_seconds) is not int
                or not 1 <= lease_seconds <= 3600):
            raise OrchestrationError('worker and lease_seconds required')
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            self._refresh(db)
            row = db.execute('SELECT * FROM research_tasks WHERE id=?', (task_id,)).fetchone()
            if row is None or row['status'] != 'ready' or any(
                    not self._dependency_complete(db, parent) for parent in json.loads(row['depends_on'])):
                raise OrchestrationError('task is not ready')
            contract = json.loads(row['execution_contract']) if row['execution_contract'] else None
            if row['attempts'] >= min(row['max_attempts'], contract['resource_budget']['max_operations'] if contract else row['max_attempts']):
                self._block_row(db, task_id, OperationBlocked(
                    'operation_budget_exhausted', 'Execution operation budget exhausted',
                    state='EXHAUSTED_RESEARCH_BUDGET', target=row['name'],
                    context=digest(contract['resource_budget'] if contract else {'max_attempts': row['max_attempts']}), retry_when='new separately authorized research contract'))
                db.commit()
                raise OrchestrationError('execution operation budget exhausted')
            token, now = uuid.uuid4().hex, time.time()
            db.execute('''UPDATE research_tasks SET status='running',execution_state='RUNNING',attempts=attempts+1,
                       worker=?,token=?,lease_until=?,updated_at=? WHERE id=?''',
                       (worker, token, now + lease_seconds, now, task_id))
            self._event(db, task_id, 'claimed', {'worker': worker, 'attempt': row['attempts'] + 1})
            claimed = db.execute('SELECT * FROM research_tasks WHERE id=?', (task_id,)).fetchone()
            db.commit()
            return self._row(claimed)

    @staticmethod
    def _dependency_complete(db, task_id):
        row = db.execute('SELECT status,execution_state FROM research_tasks WHERE id=?', (task_id,)).fetchone()
        return row is not None and row['status'] == 'completed' and row['execution_state'] == 'COMPLETED_VERIFIED'

    def _owned(self, db, task_id, worker, token):
        row = db.execute('SELECT * FROM research_tasks WHERE id=?', (task_id,)).fetchone()
        if (row is None or row['status'] != 'running' or row['worker'] != worker
                or not isinstance(token, str) or not token or row['token'] != token
                or row['lease_until'] < time.time()):
            raise OrchestrationError('task lease expired or token does not own it')
        return row

    def checkpoint(self, task_id: str, worker: str, token: str, value: dict) -> None:
        if type(value) is not dict:
            raise OrchestrationError('checkpoint must be an object')
        body = self._json(value)
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            self._owned(db, task_id, worker, token)
            db.execute('UPDATE research_tasks SET checkpoint=?,updated_at=? WHERE id=?',
                       (body, time.time(), task_id))
            self._event(db, task_id, 'checkpoint', {'worker': worker})
            db.commit()

    def pause(self, task_id: str, worker: str, token: str, value: dict | None = None) -> None:
        body = self._json(value) if value is not None else None
        if value is not None and type(value) is not dict:
            raise OrchestrationError('checkpoint must be an object')
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            self._owned(db, task_id, worker, token)
            # Pausing is not a failed attempt, so a max_attempts=1 task may resume.
            db.execute('''UPDATE research_tasks SET status='paused',execution_state='WAITING_DEPENDENCY',attempts=attempts-1,
                       checkpoint=COALESCE(?,checkpoint),worker=NULL,token=NULL,lease_until=NULL,
                       updated_at=? WHERE id=?''', (body, time.time(), task_id))
            self._event(db, task_id, 'paused', {'worker': worker})
            db.commit()

    def resume(self, task_id: str) -> None:
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT status FROM research_tasks WHERE id=?', (task_id,)).fetchone()
            if row is None or row['status'] != 'paused':
                raise OrchestrationError('only paused tasks may resume')
            db.execute("UPDATE research_tasks SET status='ready',execution_state='READY',updated_at=? WHERE id=?", (time.time(), task_id))
            self._event(db, task_id, 'resumed')
            db.commit()

    def finish(self, task_id: str, worker: str, token: str, result, *, checkpoint: dict | None = None,
               receipt: dict | None = None) -> None:
        if checkpoint is not None and type(checkpoint) is not dict:
            raise OrchestrationError('checkpoint must be an object')
        body = self._json(result)
        saved = self._json(checkpoint) if checkpoint is not None else None
        with self._db() as db:
            task = self._row(self._owned(db, task_id, worker, token))
        contract = task['execution_contract'] or default_contract(task['name'], task['payload'], self.path, task['max_attempts'])
        if receipt is None:
            raise ContractError('actual operation-specific execution receipt required')
        verification = verify_result(contract, result, receipt)
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            self._owned(db, task_id, worker, token)
            db.execute('''UPDATE research_tasks SET status='completed',result=?,execution_state=?,verification=?,
                       checkpoint=COALESCE(?,checkpoint),worker=NULL,token=NULL,lease_until=NULL,
                       error=NULL,updated_at=? WHERE id=?''',
                       (body, 'COMPLETED_VERIFIED' if verification else 'FAILED_TECHNICAL',
                        self._json(verification) if verification else None, saved, time.time(), task_id))
            self._event(db, task_id, 'completed', {'worker': worker, 'verified': verification is not None})
            db.commit()

    def fail(self, task_id: str, worker: str, token: str, *, error: str,
             retryable: bool = True) -> str:
        if type(error) is not str or not error or type(retryable) is not bool:
            raise OrchestrationError('nonempty error and boolean retryable required')
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = self._owned(db, task_id, worker, token)
            contract = json.loads(row['execution_contract']) if row['execution_contract'] else {}
            uncertain = db.execute("SELECT 1 FROM execution_effects WHERE task_id=? AND state='prepared'", (task_id,)).fetchone()
            if retryable and (uncertain or not contract.get('retry_safe', False)):
                self._block_row(db, task_id, OperationBlocked(
                    'retry_requires_reconciliation', error, state='FAILED_TECHNICAL',
                    target=row['name'], context=token, retry_when='existing effects reconciled before retry'))
                db.commit()
                return 'blocked'
            status = 'ready' if retryable and row['attempts'] < row['max_attempts'] else 'failed'
            db.execute('''UPDATE research_tasks SET status=?,error=?,execution_state=?,worker=NULL,token=NULL,
                       lease_until=NULL,updated_at=? WHERE id=?''',
                       (status, error, 'READY' if status == 'ready' else 'FAILED_TECHNICAL', time.time(), task_id))
            self._event(db, task_id, 'failed_attempt', {'status': status, 'error': error})
            db.commit()
            return status

    def _block_row(self, db, task_id, error):
        row = db.execute('SELECT * FROM research_tasks WHERE id=?', (task_id,)).fetchone()
        target = error.target if error.target is not None else {'operation': row['name'], 'payload': json.loads(row['payload'])}
        root_id = digest({'object': target, 'code': error.code})
        prior = db.execute('SELECT * FROM execution_blockers WHERE root_id=?', (root_id,)).fetchone()
        request_required = prior is None
        attempts = json.loads(prior['attempted']) if prior else []
        for attempt in error.attempted:
            if attempt not in attempts:
                attempts.append(attempt)
        alternatives = error.alternatives or [r['id'] for r in db.execute(
            "SELECT id FROM research_tasks WHERE status='ready' AND id<>? ORDER BY priority DESC,created_at", (task_id,))]
        now = time.time()
        db.execute('''INSERT INTO execution_blockers
            (root_id,object,reason_code,reason,original_exception,attempted,independent_tasks,retry_when,context,created_at,updated_at)
            VALUES(?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(root_id) DO UPDATE SET
            reason=excluded.reason,original_exception=excluded.original_exception,attempted=excluded.attempted,
            independent_tasks=excluded.independent_tasks,retry_when=excluded.retry_when,context=excluded.context,
            resolved=0,updated_at=excluded.updated_at''',
            (root_id, self._json(target), error.code, str(error), repr(error.__cause__) if error.__cause__ else str(error),
             self._json(attempts), self._json(alternatives), self._json(error.retry_when), error.context, now, now))
        db.execute('''UPDATE research_tasks SET status='blocked',execution_state=?,blocker_id=?,error=?,
                   worker=NULL,token=NULL,lease_until=NULL,updated_at=? WHERE id=?''',
                   (error.state, root_id, str(error), now, task_id))
        self._event(db, task_id, 'blocked', {'root_id': root_id, 'code': error.code,
                                            'state': error.state, 'request_required': request_required})
        return {'root_id': root_id, 'request_required': request_required}

    def block_operation(self, task_id, error, *, worker=None, token=None):
        if not isinstance(error, OperationBlocked):
            raise OrchestrationError('structured operation blocker required')
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT status FROM research_tasks WHERE id=?', (task_id,)).fetchone()
            if row is None or row['status'] not in {'ready', 'running'}:
                raise OrchestrationError('only ready or owned running tasks may be blocked')
            if row['status'] == 'running':
                self._owned(db, task_id, worker, token)
            result = self._block_row(db, task_id, error)
            db.commit()
            return result

    def block(self, task_id: str, reason: str) -> None:
        if not isinstance(reason, str) or not reason.strip():
            raise OrchestrationError('block requires a reason')
        if not (row := self.get(task_id)) or row['status'] != 'ready':
            raise OrchestrationError('only ready tasks may be blocked')
        self.block_operation(task_id, OperationBlocked('permission_required', reason))

    def unblock(self, task_id: str, *, retry_context: str | None = None) -> None:
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM research_tasks WHERE id=?', (task_id,)).fetchone()
            if row is None or row['status'] != 'blocked':
                raise OrchestrationError('only blocked tasks may be unblocked')
            if row['execution_state'] == 'EXHAUSTED_RESEARCH_BUDGET':
                raise OrchestrationError('exhausted research requires a new authorized contract')
            contract = json.loads(row['execution_contract']) if row['execution_contract'] else {}
            prior = db.execute('SELECT * FROM execution_blockers WHERE root_id=?', (row['blocker_id'],)).fetchone()
            if contract.get('verification_mode') != 'handler_return' and prior and (
                    not isinstance(retry_context, str) or not retry_context or retry_context == prior['context']):
                raise OrchestrationError('blocker context must change before reevaluation')
            if prior:
                db.execute('UPDATE execution_blockers SET resolved=1,updated_at=? WHERE root_id=?', (time.time(), prior['root_id']))
            db.execute("UPDATE research_tasks SET status='ready',execution_state='READY',error=NULL,updated_at=? WHERE id=?",
                       (time.time(), task_id))
            self._event(db, task_id, 'unblocked', {'retry_context': retry_context})
            db.commit()

    def blockers(self):
        with self._db() as db:
            rows = db.execute('SELECT * FROM execution_blockers ORDER BY created_at,root_id').fetchall()
        return [{**dict(row), **{key: json.loads(row[key]) for key in
                 ('object', 'attempted', 'independent_tasks', 'retry_when')}} for row in rows]

    def reevaluate_blocked(self, permission_callback, context, *, task_ids=None):
        """Recheck only affected permission blockers, and only when their policy fingerprint changes."""
        checked = []
        for task in self.list_tasks():
            if task_ids is not None and task['id'] not in task_ids:
                continue
            if task['status'] != 'blocked' or task['execution_state'] != 'BLOCKED_PERMISSION':
                continue
            blocker = next((b for b in self.blockers() if b['root_id'] == task['blocker_id']), None)
            if not blocker or blocker['context'] == context:
                continue
            try:
                decision = permission_callback(task)
            except Exception as exc:
                error = OperationBlocked('permission_callback_error', f'{type(exc).__name__}: {exc}',
                                         state='FAILED_TECHNICAL', target=blocker['object'], context=context,
                                         attempted=['policy_rechecked'], retry_when='permission checker repaired')
                error.__cause__ = exc
                with self._db() as db:
                    db.execute('BEGIN IMMEDIATE')
                    self._block_row(db, task['id'], error)
                    db.commit()
                checked.append(task['id'])
                continue
            allowed = decision is True or isinstance(decision, dict) and decision.get('allowed') is True
            if allowed:
                self.unblock(task['id'], retry_context=context)
            else:
                reason = decision.get('reason', 'permission_denied') if isinstance(decision, dict) else str(decision)
                with self._db() as db:
                    db.execute('BEGIN IMMEDIATE')
                    self._block_row(db, task['id'], OperationBlocked(
                        blocker['reason_code'], reason, target=blocker['object'], context=context,
                        retry_when=blocker['retry_when'], attempted=['policy_rechecked']))
                    db.commit()
            checked.append(task['id'])
        return checked

    def save_evidence(self, evidence_id, record):
        body = self._json(record)
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            old = db.execute('SELECT record FROM execution_evidence WHERE evidence_id=?', (evidence_id,)).fetchone()
            if old and old['record'] != body:
                raise OrchestrationError('immutable execution evidence already exists')
            db.execute('INSERT OR IGNORE INTO execution_evidence VALUES(?,?,?)', (evidence_id, body, time.time()))
            db.commit()
        return evidence_id

    def evidence(self, evidence_id):
        with self._db() as db:
            row = db.execute('SELECT record FROM execution_evidence WHERE evidence_id=?', (evidence_id,)).fetchone()
        return json.loads(row['record']) if row else None

    def effect_once(self, task_id, worker, token, effect_key, action, *, reconcile=None):
        """Never replay an uncertain effect; reconcile it or leave an explicit blocker."""
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            self._owned(db, task_id, worker, token)
            old = db.execute('SELECT * FROM execution_effects WHERE task_id=? AND effect_key=?',
                             (task_id, effect_key)).fetchone()
            if old and old['state'] == 'done':
                return json.loads(old['result'])
            if old and reconcile is None:
                raise OperationBlocked('uncertain_effect', 'Effect requires reconciliation, not replay',
                                       state='FAILED_TECHNICAL', target={'task': task_id, 'effect': effect_key},
                                       retry_when='supply verified reconciliation of existing effect')
            if not old:
                db.execute("INSERT INTO execution_effects VALUES(?,?,'prepared',NULL,?)",
                           (task_id, effect_key, time.time()))
            db.commit()
        result = reconcile() if old else action()
        body = self._json(result)
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            self._owned(db, task_id, worker, token)
            db.execute("UPDATE execution_effects SET state='done',result=?,updated_at=? WHERE task_id=? AND effect_key=?",
                       (body, time.time(), task_id, effect_key))
            db.commit()
        return result

    def _permission_event(self, task_id: str, allowed: bool, reason: str | None = None) -> None:
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            self._event(db, task_id, 'permission_decision', {'allowed': allowed, 'reason': reason})
            db.commit()

    def get(self, task_id: str) -> dict | None:
        with self._db() as db:
            return self._row(db.execute('SELECT * FROM research_tasks WHERE id=?', (task_id,)).fetchone())

    def events(self, task_id: str | None = None) -> list[dict]:
        with self._db() as db:
            rows = db.execute('SELECT * FROM research_events WHERE (? IS NULL OR task_id=?) ORDER BY id',
                              (task_id, task_id)).fetchall()
            return [{**dict(row), 'detail': json.loads(row['detail'])} for row in rows]

    def run_one(self, handlers: dict, *, permission_callback=None, selector=None,
                worker: str = 'local', lease_seconds: int = 300, policy_context: str = '', task_ids=None) -> dict | None:
        """Run one handler(kind,payload,checkpoint) -> result or (result, checkpoint).

        Denied tasks are blocked and skipped. KeyboardInterrupt/process death leaves
        a fenced lease for later recovery. The result includes id/kind/status/result/error.
        """
        while available := self.next_ready():
            available = [task for task in available if task_ids is None or task['id'] in task_ids]
            if not available:
                break
            task_id = selector(available) if selector else available[0]['id']
            if task_id not in {task['id'] for task in available}:
                raise OrchestrationError('selector returned a task that is not ready')
            selected = next(task for task in available if task['id'] == task_id)
            if permission_callback is not None:
                try:
                    decision = permission_callback(selected)
                except Exception as exc:
                    error = OperationBlocked('permission_callback_error', f'permission callback error: {type(exc).__name__}: {exc}',
                                             state='FAILED_TECHNICAL', context=policy_context,
                                             retry_when='permission checker implementation or inputs change')
                    error.__cause__ = exc
                    self.block_operation(task_id, error)
                    continue
                allowed = decision is True or isinstance(decision, dict) and decision.get('allowed') is True
                if not allowed:
                    reason = (decision.get('reason', 'permission denied') if isinstance(decision, dict)
                              else decision if isinstance(decision, str) and decision.strip() else 'permission denied')
                    self._permission_event(task_id, False, reason)
                    self.block_operation(task_id, OperationBlocked(
                        decision.get('code', 'permission_required') if isinstance(decision, dict) else 'permission_required', reason,
                        target={'operation': selected['name'], 'scope': selected['payload'].get('scope', selected['payload'])},
                        context=policy_context, retry_when='effective authorization state changes'))
                    continue
                self._permission_event(task_id, True)
            contract = selected['execution_contract'] or default_contract(
                selected['name'], selected['payload'], self.path, selected['max_attempts'])
            if (selected['name'] not in handlers or not callable(handlers[selected['name']])
                    or contract and 'handler:' + selected['name'] not in contract['allowed_tools']):
                self.block_operation(task_id, OperationBlocked(
                    'handler_unavailable', 'no authorized handler for task name', state='FAILED_TECHNICAL',
                    target=selected['name'], retry_when='compatible authorized handler registered'))
                continue
            try:
                task = self.claim(task_id, worker, lease_seconds=lease_seconds)
            except OrchestrationError:
                if self.get(task_id)['execution_state'] == 'EXHAUSTED_RESEARCH_BUDGET':
                    continue
                raise
            try:
                started = time.monotonic()
                with execution_deadline(min(contract['resource_budget']['max_seconds'], lease_seconds - 0.1)):
                    outcome = handlers[task['name']](task['name'], task['payload'], task['checkpoint'])
                receipt = {'invoked': True, 'handler': task['name'], 'elapsed_seconds': time.monotonic() - started}
                if isinstance(outcome, tuple) and len(outcome) == 2:
                    result, saved = outcome
                    self.finish(task_id, worker, task['token'], result, checkpoint=saved, receipt=receipt)
                else:
                    self.finish(task_id, worker, task['token'], outcome, receipt=receipt)
            except Exception as exc:
                if isinstance(exc, OperationBlocked):
                    error = exc
                elif isinstance(exc, PermissionError):
                    error = OperationBlocked('harness_or_os_permission_required', str(exc), context=policy_context,
                                             retry_when='Harness or operating-system permission changes')
                    error.__cause__ = exc
                elif isinstance(exc, FileNotFoundError):
                    error = OperationBlocked('required_data_missing', str(exc), state='BLOCKED_DATA',
                                             target=exc.filename or task['name'], retry_when='required authorized resource becomes available')
                    error.__cause__ = exc
                elif not (contract or {}).get('retry_safe', False) or isinstance(exc, ContractError):
                    error = OperationBlocked(type(exc).__name__, f'{type(exc).__name__}: {exc}',
                                             state='FAILED_TECHNICAL', target=task['name'],
                                             retry_when='technical cause repaired and existing effects reconciled')
                    error.__cause__ = exc
                else:
                    error = None
                try:
                    if error is not None:
                        self.block_operation(task_id, error, worker=worker, token=task['token'])
                    else:
                        self.fail(task_id, worker, task['token'], error=f'{type(exc).__name__}: {exc}')
                except OrchestrationError:
                    # An expired worker cannot overwrite a reclaimed execution.
                    pass
            record = self.get(task_id)
            return {'id': task_id, 'kind': record['name'], 'status': record['status'],
                    'result': record['result'], 'error': record['error']}
        return None

    def run_next(self, worker: str, handlers: dict, *, selector=None,
                 permission_callback=None, lease_seconds: int = 300, policy_context: str = '') -> dict | None:
        return self.run_one(handlers, worker=worker, selector=selector,
                            permission_callback=permission_callback, lease_seconds=lease_seconds,
                            policy_context=policy_context)

    def run_pending(self, handlers, *, max_tasks=10, permission_callback=None, worker='local', policy_context='', task_ids=None):
        """A finite drain continues independent work after a blocked or failed operation."""
        if type(max_tasks) is not int or not 1 <= max_tasks <= 100:
            raise OrchestrationError('finite max_tasks in 1..100 required')
        outcomes = []
        for _ in range(max_tasks):
            result = self.run_one(handlers, permission_callback=permission_callback, worker=worker,
                                  policy_context=policy_context, task_ids=task_ids)
            if result is None:
                break
            outcomes.append(result)
        return outcomes


Store = ResearchOrchestrator
