"""One bounded offline research cycle over invented bars; no model or model code runs."""
import hashlib
from datetime import datetime, timezone
from pathlib import Path

from .core import TaskStore
from .storage import archive_database_path
from .execution import _bytes, _run_lock
from .research_spec import run_research_spec
from .runtime import RuntimeFailure
from .x1_review import _freeze


_SPEC = {'version': 1, 'experiment': 'future_path_invariance', 'future_close': 9}
_QUESTION = {'objective': 'synthetic future-path invariance for a fixed teaching rule',
             'sources': [{'id': 'synthetic:invented-bars',
                          'content': 'Invented 24-session path; no downloaded observations.',
                          'branch': 'common', 'frozen': True}]}
_A9_ARTIFACT = {'kind': 'synthetic_declarative_a9',
                'hypothesis': 'Changing a later close cannot change earlier decisions or fills.',
                'inputs': ['synthetic:invented-bars'],
                'method': 'Trusted future_path_invariance validator, future_close 9; code is review-only.',
                'expected_observation': 'Earlier decisions and account events match; later paths differ.',
                'spec': _SPEC}
_VALIDATION_CHECKS = ['generated fixture has a non-vacuous entry and fill',
                      'prefix decisions and account events match under future change']
_WORKER = 'offline-trusted-validator'


def _audit(result):
    return {'role': 'A6', 'review': ('Local deterministic audit, NOT an A6 model call: '
            'single generated path and non-vacuous prefix only; no market efficacy claim.'),
            'limitations': result['limitations'] + ['X1 was not called; no independent model audit.']}


def run_offline_research(output):
    """Archive a single fixed question, trusted synthetic check and local audit."""
    run_id = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    root = Path(output) / run_id
    root.mkdir(parents=True, exist_ok=False, mode=0o700)
    with _run_lock(root):
        store = TaskStore(archive_database_path(root / 'tasks.sqlite3'))
        previous = None

        def record(role, kind, name, value):
            nonlocal previous
            task = store.submit(role, kind, {'objective': f'synthetic offline {name}', 'sources': []},
                                idempotency_key=f'{run_id}:{name}', depends_on=[previous] if previous else [],
                                max_attempts=1, timeout_seconds=30)
            claimed = store.claim(_WORKER, role=role, kinds=[kind], task_id=task['id'])
            if claimed is None or claimed['id'] != task['id']:
                raise RuntimeFailure('offline task dependency was not ready')
            _freeze(root / name, value)
            store.complete(task['id'], _WORKER, name, _bytes(value).decode('utf-8'),
                           lease_token=claimed['lease_token'])
            previous = task['id']
            return hashlib.sha256(_bytes(value)).hexdigest()

        record('A0', 'study', 'task.json', _QUESTION)
        feasibility = {'mode': 'LOCAL_DETERMINISTIC_NOT_A0_MODEL', 'question': _QUESTION['objective'],
                       'available_data': 'freshly generated bars only', 'real_data_feasible': False,
                       'hypothesis': _A9_ARTIFACT['hypothesis'],
                       'failure_criterion': 'Any pre-change decision or account event differs.'}
        record('A0', 'study', 'feasibility.json', feasibility)
        result = run_research_spec(_SPEC)
        task_sha = hashlib.sha256(_bytes(_QUESTION)).hexdigest()
        artifact_sha = record('A9', 'study', 'a9.json',
                              dict(_A9_ARTIFACT, python_artifact=result['python_artifact']))
        record('A9', 'documentation', 'code-review.txt.json',
               {'mode': 'REVIEW_ONLY_NOT_EXECUTED', 'text': result['python_artifact'], 'spec': result['spec']})
        validation = {'status': 'passed' if result['verified'] else 'failed',
                      'task_sha256': task_sha, 'artifact_sha256': artifact_sha,
                      'checks': _VALIDATION_CHECKS}
        record('A9', 'study', 'validation.json', validation)
        record('A6', 'review', 'a6.json', _audit(result))
        record('A2', 'archive', 'evidence.json',
               {'mode': 'SYNTHETIC_ONLY', 'validator': result, 'x1_status': 'not_run',
                'model_roles_called': [], 'external_data_sent': False})
        followup = {'mode': 'LOCAL_DETERMINISTIC_NOT_A0_MODEL',
                    'selection': 'manual_review_required' if result['verified'] else 'investigate_fixture_failure',
                    'reason': 'One generated path cannot establish general causal correctness or market utility.',
                    'no_new_task_scheduled': True}
        record('A0', 'followup', 'next.json', followup)
    return {'directory': str(root), 'database': str(store.path), 'status': 'offline_complete', 'validation': validation['status'],
            'next': followup['selection'], 'x1_status': 'not_run', 'model_roles_called': []}
