"""Run bounded local maintenance and method-review tasks in the existing Registry."""
from __future__ import annotations

import argparse
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3

from .artifact_hygiene import scan_artifacts
from .automation_compatibility import probe_compatibility, REVIEWED_COMMIT
from .execution_contract import OperationBlocked, digest, verify_result
from .research_continuation import prepare_review, execute_review, review_key
from .research_orchestrator import Store
from .research_permissions import AuthorizationLedger, PermissionManager, ROOT, DEFAULT_CONSENT
from .strategy_optimization_v4 import DEFAULT_GRANT, DEFAULT_STATE, _validate_state_path

GOAL = "MarketLab Execution Reliability Fix: execute authorized local fixes, isolate blockers, resume evidence-bearing research and minimize documents"


def contract_for(kind, operation, state, *, assertions, outputs=None, read_paths=None):
    return {
        "original_goal": GOAL, "required_operations": [operation],
        "allowed_tools": ["handler:" + kind, "python_standard_library", "sqlite"],
        "paths": {"read": [str(p.resolve()) for p in (read_paths or [ROOT])],
                  "write": [str((state / "queue.sqlite3").resolve()), str((state / "memory.sqlite3").resolve())]},
        "authorization": {"basis": "explicit current Execution Reliability Fix request",
                          "source": "existing_project_artifacts_only", "market_data": False,
                          "network_market_collection": False, "plugin_install": False, "trading": False},
        "expected_outputs": outputs or [{"kind": "task_result"}], "assertions": assertions,
        "resource_budget": {"max_operations": 1, "max_seconds": 120},
        "completion_condition": "actual operation receipt, acceptance assertions and persisted outputs verified",
        "stop_conditions": ["required_permission_missing", "resource_budget_exhausted", "unsafe_or_unverified_plugin"],
        "retry_safe": True,
    }


def preservation_snapshot(root, state):
    """Fingerprint retained evidence, without interpreting market observations."""
    root, state = Path(root).resolve(), Path(state).resolve()
    files = {}
    for base in (root / "config", root / "runs"):
        if not base.is_dir():
            continue
        for file in sorted(base.rglob('*')):
            if not file.is_file() or file.is_symlink() or any(p.is_symlink() for p in file.parents if p != root.parent):
                continue
            if file.suffix.lower() in {'.csv', '.sqlite3', '.sqlite', '.db'} or file.name.endswith(('-wal', '-shm')):
                continue
            relative = str(file.relative_to(root))
            files[relative] = hashlib.sha256(file.read_bytes()).hexdigest()
    rows = {}
    for name, table, key in [('queue.sqlite3', 'research_tasks', 'id'), ('memory.sqlite3', 'research', 'task_id'),
                              ('memory.sqlite3', 'knowledge', None)]:
        path = state / name
        if not path.exists():
            continue
        with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
            columns = [r[1] for r in db.execute(f'PRAGMA table_info("{table}")')
                       if r[1] not in {'execution_contract', 'execution_state', 'verification', 'blocker_id'}]
            query = ','.join('"' + c + '"' for c in columns)
            values = db.execute(f'SELECT {query} FROM "{table}" ORDER BY rowid').fetchall()
        rows[name + ':' + table] = {digest(list(row)): list(row) for row in values}
    return {'files': files, 'rows': rows, 'csv_read': False}


def verify_preservation(before, after):
    missing = [path for path, sha in before['files'].items() if after['files'].get(path) != sha]
    for table, rows in before['rows'].items():
        missing.extend(table + ':' + sha for sha in rows if sha not in after['rows'].get(table, {}))
    if missing:
        raise ValueError('retained research evidence changed: ' + ', '.join(missing[:5]))
    return {'passed': True, 'retained_files': len(before['files']),
            'retained_database_rows': sum(len(rows) for rows in before['rows'].values()), 'csv_read': False}


def _policy(ledger, kind, state):
    return ledger.check({"project": str(ROOT), "source": "local_project", "operation": kind,
                         "purpose": "execution_reliability", "paths": [str(state)]})


def _local_grants(ledger, kinds, state):
    for kind in kinds:
        ledger.record_grant({"authorization_id": "execution-reliability-request:" + kind,
            "project": str(ROOT), "source": "local_project", "operation": kind,
            "purpose": "execution_reliability", "paths": [str(state)],
            "basis": GOAL + "; current explicit human request, local artifacts only, finite operations",
            "valid_from": "2026-10-25", "valid_until": "2026-10-26"})
    # The task grant is deliberately finite; a future run does not silently renew it.


def run(state=DEFAULT_STATE, *, automation_source=None, root=ROOT):
    state = _validate_state_path(Path(state))
    root = Path(root).resolve()
    if root != ROOT.resolve():
        raise ValueError('maintenance entry is bound to this project root')
    if not (state / 'queue.sqlite3').is_file() or not (state / 'memory.sqlite3').is_file():
        raise ValueError('existing Registry and Memory required')
    before = preservation_snapshot(root, state)
    store = Store(state / 'queue.sqlite3')
    ledger = AuthorizationLedger(state / 'queue.sqlite3')
    kinds = ['reliability_method_review', 'reliability_hygiene', 'reliability_compatibility']
    _local_grants(ledger, kinds, state)
    code_hash = digest({name: hashlib.sha256((ROOT / 'marketlab' / name).read_bytes()).hexdigest() for name in (
        'execution_reliability.py', 'execution_contract.py', 'research_orchestrator.py',
        'research_permissions.py', 'research_memory.py', 'research_continuation.py',
        'artifact_hygiene.py', 'automation_compatibility.py')})
    tasks, reused = [], []
    preparation_error = None
    try:
        prepared = prepare_review(state, manager=PermissionManager(
            DEFAULT_GRANT, DEFAULT_CONSENT, ledger_path=state / 'queue.sqlite3'))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        preparation_error = {'type': type(exc).__name__, 'message': str(exc),
                             'state': 'BLOCKED_DATA' if isinstance(exc, OSError) else 'FAILED_TECHNICAL'}
        prepared = {'preparation_error': preparation_error}
    memory_key = review_key(prepared)
    document_inputs = {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
                       for p in [root / 'README.md', root / 'AGENTS.md', *sorted((root / 'docs').glob('*.md'))]
                       if p.is_file() and not p.is_symlink()}
    source_inputs = {}
    if automation_source:
        source_root = Path(automation_source).resolve()
        for relative in ('package.json', 'src/index.ts', 'src/rpc.ts', 'src/executor.ts', 'src/service.ts', 'src/tools.ts'):
            path = source_root / relative
            if path.is_file() and not path.is_symlink() and path.resolve().is_relative_to(source_root) and path.stat().st_size <= 2_000_000:
                source_inputs[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
    definitions = [
        (kinds[0], memory_key + ':' + code_hash, prepared,
         contract_for(kinds[0], 'method_review', state, assertions=[
             {'field': 'evidence_kind', 'equals': 'method_review'},
             {'field': 'optimization_performed', 'equals': False}], outputs=[
             {'kind': 'sqlite', 'path': str(state / 'memory.sqlite3'), 'table': 'research',
              'key_column': 'task_id', 'key': memory_key}] if preparation_error is None else None)),
        (kinds[1], 'execution-reliability:hygiene:' + code_hash + ':' + digest(document_inputs), {},
         contract_for(kinds[1], 'artifact_classification', state, assertions=[
             {'field': 'mode', 'equals': 'classify_only'}, {'field': 'deleted', 'equals': []}])),
        (kinds[2], 'execution-reliability:compatibility:' + REVIEWED_COMMIT + ':' + code_hash + ':' + digest(source_inputs),
         {'source_root': str(Path(automation_source).resolve()) if automation_source else None},
         contract_for(kinds[2], 'compatibility_probe', state, assertions=[
             {'field': 'runtime_execution', 'equals': 'not_performed'},
             {'field': 'end_to_end', 'equals': 'unverified'}],
             read_paths=[ROOT] + ([Path(automation_source)] if automation_source else []))),
    ]
    # Source fingerprints, rather than disposable directory names, identify a probe run.
    for kind, key, payload, contract in definitions:
        existing = next((task for task in store.list_tasks() if task['idempotency_key'] == key), None)
        if existing is not None:
            if existing['status'] == 'completed' and existing['verification']:
                try:
                    verified = verify_result(existing['execution_contract'], existing['result'], existing['verification']['receipt'])
                    if verified['outputs'] != existing['verification']['outputs']:
                        raise ValueError('cached execution artifact fingerprint changed; reconcile rather than replay')
                except (ValueError, OSError, sqlite3.Error) as exc:
                    failed = store.create(kind, {'cached_task_id': existing['id']},
                        key='execution-reliability:invalid-cache:' + existing['id'] + ':' + digest(str(exc)),
                        max_attempts=1, contract=existing['execution_contract'])
                    if failed['status'] == 'ready':
                        error = OperationBlocked('cached_artifact_invalid', str(exc), state='BLOCKED_DATA',
                            target=existing['id'], retry_when='restore the bound artifact or register a separate justified execution')
                        error.__cause__ = exc
                        store.block_operation(failed['id'], error)
                    tasks.append(store.get(failed['id']))
                    continue
                reused.append(existing['id'])
            tasks.append(existing)
            continue
        tasks.append(store.create(kind, payload, key=key, max_attempts=1, contract=contract))

    def compatibility(_kind, payload, _saved):
        source = payload.get('source_root')
        if not source or not Path(source).is_dir():
            raise OperationBlocked('pinned_plugin_source_required', 'Pinned local plugin source required for offline probe',
                                   state='BLOCKED_DATA', target='automation_compatibility',
                                   retry_when='reviewed pinned source is supplied; no plugin installation')
        result = probe_compatibility(source)
        result['execution'] = {'operations': ['compatibility_probe'], 'evidence_kind': 'source_contract_test'}
        return result

    def hygiene(*_):
        result = scan_artifacts(root)
        result['execution'] = {'operations': ['artifact_classification'], 'evidence_kind': 'file_inventory'}
        return result

    def method_review(_kind, payload, _saved):
        if 'preparation_error' in payload:
            problem = payload['preparation_error']
            raise OperationBlocked('v4_artifact_preparation_failed', problem['type'] + ': ' + problem['message'],
                state=problem['state'], target='v4_method_review', attempted=['read_bound_frozen_artifacts'],
                retry_when='required frozen artifacts become readable and internally consistent')
        return execute_review(state, payload)

    handlers = {kinds[0]: method_review, kinds[1]: hygiene, kinds[2]: compatibility}
    policy = lambda task: _policy(ledger, task['name'], state)
    context = ledger.fingerprint()
    owned_ids = {task['id'] for task in tasks}
    store.reevaluate_blocked(policy, context, task_ids=owned_ids)
    outcomes = store.run_pending(handlers, max_tasks=3, permission_callback=policy,
                                 worker='execution-reliability', policy_context=context, task_ids=owned_ids)
    selected = [store.get(task['id']) for task in tasks]
    probe = next((task['result'] for task in selected if task['name'] == kinds[2] and task['result']), None)
    if probe and probe['status'] == 'incompatible':
        isolated = store.create('automation_dispatch_isolated', {'version': '0.1.7', 'commit': REVIEWED_COMMIT},
                               key='execution-reliability:isolated-plugin:' + REVIEWED_COMMIT, max_attempts=1)
        if isolated['status'] == 'ready':
            store.block_operation(isolated['id'], OperationBlocked(
                'plugin_rpc_incompatible', 'Community automation is isolated; local research does not depend on it',
                state='FAILED_TECHNICAL', target='dsh-automation:0.1.7', context=probe['contract_sha256'],
                attempted=['offline_source_contract_probe'],
                alternatives=[task['id'] for task in selected if task['name'] != kinds[2]],
                retry_when='compatible RPC, dependency/lifecycle safety and true isolated runtime tests pass'))
    preservation = verify_preservation(before, preservation_snapshot(root, state))
    evidence = {
        'operation': 'execution_reliability', 'code_sha256': code_hash,
        'tasks': [{'id': task['id'], 'kind': task['name'], 'execution_state': task['execution_state']} for task in selected],
        'preservation': preservation,
        'v4': ({'search': 'EXHAUSTED_RESEARCH_BUDGET', 'selected': prepared['selected_candidate_id'],
                'baseline': prepared['baseline_parameters'], 'new_search_authorized': False,
                'independent_new_window_verified': False, 'new_optimization_performed': False}
               if preparation_error is None else {'status': 'unavailable', 'error': preparation_error,
                                                  'new_optimization_performed': False}),
        'created_markdown': [], 'plugin_installed': False,
    }
    evidence_key = 'execution-reliability:run:' + digest(evidence)
    store.save_evidence(evidence_key, evidence)
    return {**evidence, 'evidence_id': evidence_key, 'database': str(state / 'queue.sqlite3'),
            'reused_task_ids': reused, 'executed_task_ids': [item['id'] for item in outcomes],
            'blockers': store.blockers()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--state', type=Path, default=DEFAULT_STATE)
    parser.add_argument('--automation-source', type=Path)
    args = parser.parse_args()
    result = run(args.state, automation_source=args.automation_source)
    print(json.dumps(result, ensure_ascii=False, sort_keys=True, allow_nan=False))
    required = ['reliability_method_review', 'reliability_hygiene']
    if args.automation_source is not None:
        required.append('reliability_compatibility')
    return 0 if all(any(t['kind'] == kind and t['execution_state'] == 'COMPLETED_VERIFIED'
                       for t in result['tasks']) for kind in required) else 2


if __name__ == '__main__':
    raise SystemExit(main())
