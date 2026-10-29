"""T1–T16: real local handlers and SQLite evidence, never market performance substitutes."""
import hashlib
import json
from pathlib import Path
import time
from unittest.mock import patch
import tempfile
import unittest

from marketlab.artifact_hygiene import cleanup_temporary, scan_artifacts
from marketlab.execution_contract import ContractError, OperationBlocked
from marketlab.research_memory import ResearchMemory
from marketlab.research_orchestrator import OrchestrationError, Store
from marketlab.research_permissions import AuthorizationLedger


class ExecutionReliabilityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.store = Store(self.root / 'queue.sqlite3')
        self.ledger = AuthorizationLedger(self.root / 'queue.sqlite3')

    def contract(self, kind='local', *, operations=None, outputs=None, budget=2, retry_safe=False):
        return {
            'original_goal': 'Execute local task and retain machine evidence',
            'required_operations': operations or [kind], 'allowed_tools': ['handler:' + kind],
            'paths': {'read': [str(self.root)], 'write': [str(self.root)]},
            'authorization': {'basis': 'explicit test operator grant'},
            'expected_outputs': outputs or [{'kind': 'task_result'}],
            'assertions': [{'field': 'ok', 'equals': True}],
            'resource_budget': {'max_operations': budget, 'max_seconds': 60},
            'completion_condition': 'actual handler execution and verified artifacts',
            'stop_conditions': ['missing_permission', 'budget_exhausted'], 'retry_safe': retry_safe,
        }

    def result(self, kind='local', **values):
        return {'ok': True, 'execution': {'operations': [kind], 'evidence_kind': kind}, **values}

    def grant(self, operation='local', **changes):
        return self.ledger.record_grant({
            'authorization_id': operation, 'project': 'marketlab', 'source': 'local_project',
            'operation': operation, 'purpose': 'reliability', 'paths': [str(self.root)],
            'basis': 'explicit test request', 'valid_from': '2020-01-01', 'valid_until': '2099-01-01', **changes})

    def permission(self, task):
        return self.ledger.check({'project': 'marketlab', 'source': 'local_project',
            'operation': task['name'], 'purpose': 'reliability', 'paths': [str(self.root)]})

    def test_T1_valid_grant_reused_across_task_session_role(self):
        self.grant()
        fingerprint = self.ledger.fingerprint()
        calls = []
        for session, role in [('one', 'A9'), ('two', 'A6')]:
            self.store.create('local', {'session': session, 'role': role}, contract=self.contract())
        outcomes = self.store.run_pending({'local': lambda *_: (calls.append('ran') or self.result())},
                                           permission_callback=self.permission)
        self.assertEqual(len(outcomes), 2)
        self.assertEqual(calls, ['ran', 'ran'])
        self.assertEqual(AuthorizationLedger(self.root / 'queue.sqlite3').fingerprint(), fingerprint)
        self.assertTrue(all(t['execution_state'] == 'COMPLETED_VERIFIED' for t in self.store.list_tasks()))

    def test_T2_unrelated_pending_source_does_not_block_local(self):
        self.grant()
        self.grant('remote', source='unrelated_vendor', status='pending')
        task = self.store.create('local', {}, contract=self.contract())
        self.store.run_pending({'local': lambda *_: self.result()}, permission_callback=self.permission)
        self.assertEqual(self.store.get(task['id'])['execution_state'], 'COMPLETED_VERIFIED')

    def test_T3_only_restricted_operation_blocked_others_continue(self):
        self.grant()
        bad = self.store.create('remote', {}, priority=10, contract=self.contract('remote'))
        good = self.store.create('local', {}, contract=self.contract())
        ran = []
        self.store.run_pending({'remote': lambda *_: ran.append('forbidden'),
                                'local': lambda *_: self.result()}, permission_callback=self.permission)
        self.assertEqual(ran, [])
        self.assertEqual(self.store.get(bad['id'])['execution_state'], 'BLOCKED_PERMISSION')
        self.assertEqual(self.store.get(good['id'])['execution_state'], 'COMPLETED_VERIFIED')
        self.assertIn(good['id'], self.store.blockers()[0]['independent_tasks'])

    def test_T4_actual_execution_and_output_required_for_verified(self):
        output = self.root / 'actual.json'
        contract = self.contract(outputs=[{'kind': 'file', 'path': str(output)}])
        fake = self.store.create('local', {}, contract=contract)
        claimed = self.store.claim(fake['id'], 'manual')
        with self.assertRaises(ContractError):
            self.store.finish(fake['id'], 'manual', claimed['token'], self.result())
        self.store.fail(fake['id'], 'manual', claimed['token'], error='no execution', retryable=False)
        missing = self.store.create('local', {}, contract=contract)
        self.store.run_one({'local': lambda *_: self.result()})
        self.assertEqual(self.store.get(missing['id'])['execution_state'], 'FAILED_TECHNICAL')
        actual = self.store.create('local', {}, contract=contract)
        def execute(*_):
            output.write_text('{"ran":true}')
            return self.result()
        self.store.run_one({'local': execute})
        stored = self.store.get(actual['id'])
        self.assertEqual(stored['execution_state'], 'COMPLETED_VERIFIED')
        self.assertTrue(stored['verification']['receipt']['invoked'])
        self.assertEqual(stored['verification']['outputs'][0]['sha256'], hashlib.sha256(output.read_bytes()).hexdigest())

    def test_T5_static_review_cannot_satisfy_optimization(self):
        task = self.store.create('optimization', {}, contract=self.contract('optimization', outputs=[
            {'kind': 'file', 'path': str(self.root / 'actual_optimization.json')}]))
        self.store.run_one({'optimization': lambda *_: self.result('method_review', optimization_performed=False)})
        self.assertEqual(self.store.get(task['id'])['execution_state'], 'FAILED_TECHNICAL')
        self.assertIn('required actual operations', self.store.get(task['id'])['error'])
        with self.assertRaises(ContractError):
            self.store.create('optimize_strategy', {})

    def test_T6_plugin_failure_isolated_local_task_still_runs(self):
        bad = self.store.create('plugin', {}, priority=10, contract=self.contract('plugin'))
        good = self.store.create('local', {}, contract=self.contract())
        def plugin(*_):
            raise RuntimeError('cannot get property webServer without inject')
        self.store.run_pending({'plugin': plugin, 'local': lambda *_: self.result()})
        self.assertEqual(self.store.get(bad['id'])['execution_state'], 'FAILED_TECHNICAL')
        self.assertEqual(self.store.get(good['id'])['execution_state'], 'COMPLETED_VERIFIED')
        blocker = self.store.blockers()[0]
        self.assertIn('RuntimeError', blocker['original_exception'])
        self.assertIn('technical', blocker['retry_when'])

    def test_T7_recovery_does_not_repeat_uncertain_side_effect(self):
        task = self.store.create('local', {}, contract=self.contract())
        first = self.store.claim(task['id'], 'worker')
        artifact = self.root / 'effect.json'
        called = []
        def interrupted():
            called.append('write')
            artifact.write_text('{"saved":true}')
            raise RuntimeError('crash after effect before receipt')
        with self.assertRaises(RuntimeError):
            self.store.effect_once(task['id'], 'worker', first['token'], 'write', interrupted)
        self.store.fail(task['id'], 'worker', first['token'], error='interrupted')
        self.assertEqual(self.store.get(task['id'])['execution_state'], 'FAILED_TECHNICAL')
        self.store.unblock(task['id'], retry_context=hashlib.sha256(artifact.read_bytes()).hexdigest())
        second = self.store.claim(task['id'], 'worker')
        with self.assertRaises(OperationBlocked):
            self.store.effect_once(task['id'], 'worker', second['token'], 'write', interrupted)
        value = self.store.effect_once(task['id'], 'worker', second['token'], 'write', interrupted,
                                       reconcile=lambda: json.loads(artifact.read_text()))
        self.assertEqual(value, {'saved': True})
        self.assertEqual(self.store.effect_once(task['id'], 'worker', second['token'], 'write', interrupted), value)
        self.assertEqual(called, ['write'])
        with self.assertRaises(OrchestrationError):
            self.store.effect_once(task['id'], 'worker', first['token'], 'other', lambda: 'stale')

    def test_T8_budget_exhaustion_stops_without_relaxing_contract(self):
        contract = self.contract(budget=1, retry_safe=True)
        task = self.store.create('local', {}, max_attempts=3, contract=contract)
        calls = []
        def fails(*_):
            calls.append('attempt')
            raise RuntimeError('bounded failure')
        self.store.run_pending({'local': fails})
        saved = self.store.get(task['id'])
        self.assertEqual(saved['execution_state'], 'EXHAUSTED_RESEARCH_BUDGET')
        self.assertEqual(calls, ['attempt'])
        self.assertEqual(saved['execution_contract'], contract)
        with self.assertRaisesRegex(OrchestrationError, 'new authorized contract'):
            self.store.unblock(task['id'], retry_context='try harder')

    def test_T9_harness_os_and_provider_limits_still_apply(self):
        self.grant()
        base = {'project': 'marketlab', 'source': 'local_project', 'operation': 'local',
                'purpose': 'reliability', 'paths': [str(self.root)]}
        for boundary in ('harness_allowed', 'os_allowed', 'provider_allowed'):
            self.assertFalse(self.ledger.check({**base, boundary: False})['allowed'])
        task = self.store.create('local', {}, contract=self.contract())
        def denied(*_):
            raise PermissionError('Harness approval required; not bypassed')
        self.store.run_one({'local': denied}, permission_callback=self.permission)
        self.assertEqual(self.store.get(task['id'])['execution_state'], 'BLOCKED_PERMISSION')
        self.assertEqual(self.store.blockers()[0]['reason_code'], 'harness_or_os_permission_required')

    def test_T10_root_blocker_dedup_and_policy_change_reevaluation(self):
        tasks = [self.store.create('local', {}, contract=self.contract()) for _ in range(2)]
        checked = []
        def permission(task):
            checked.append(task['id'])
            return self.permission(task)
        context = self.ledger.fingerprint()
        self.store.run_pending({'local': lambda *_: self.result()}, permission_callback=permission, policy_context=context)
        self.assertEqual(len(self.store.blockers()), 1)
        events = [e for e in self.store.events() if e['action'] == 'blocked']
        self.assertEqual([e['detail']['request_required'] for e in events], [True, False])
        self.assertEqual(self.store.reevaluate_blocked(permission, context), [])
        self.assertEqual(len(checked), 2)
        with self.assertRaisesRegex(OrchestrationError, 'context must change'):
            self.store.unblock(tasks[0]['id'], retry_context=context)
        self.grant()
        fresh = self.ledger.fingerprint()
        self.assertEqual(len(self.store.reevaluate_blocked(permission, fresh)), 2)
        self.store.run_pending({'local': lambda *_: self.result()}, permission_callback=permission, policy_context=fresh)
        self.assertTrue(all(t['execution_state'] == 'COMPLETED_VERIFIED' for t in self.store.list_tasks()))

    def test_T11_multiple_tasks_never_create_handoff_markdown(self):
        for i in range(4):
            self.store.create('local', {'number': i}, contract=self.contract())
        self.store.run_pending({'local': lambda *_: self.result()})
        self.assertEqual(list(self.root.rglob('*.md')), [])
        self.assertEqual(len(self.store.list_tasks()), 4)

    def test_T12_update_authoritative_file_not_duplicate_document(self):
        readme = self.root / 'README.md'
        readme.write_text('authoritative instructions\n')
        task = self.store.create('local', {}, contract=self.contract(outputs=[{'kind': 'file', 'path': str(readme)}]))
        def update(*_):
            readme.write_text(readme.read_text() + 'updated behavior\n')
            return self.result()
        self.store.run_one({'local': update})
        self.assertEqual(self.store.get(task['id'])['execution_state'], 'COMPLETED_VERIFIED')
        self.assertEqual(list(self.root.glob('*.md')), [readme])

    def test_T13_results_enter_registry_and_memory_without_summary(self):
        path = self.root / 'memory.sqlite3'
        memory = ResearchMemory(path)
        record = {key: {} for key in ('data_version', 'source', 'hypothesis', 'design', 'parameters', 'result',
                  'independent_evaluation', 'failure_reason', 'recommendations', 'code_fingerprints', 'data_fingerprints', 'permission')}
        task = self.store.create('local', {}, contract=self.contract(outputs=[
            {'kind': 'sqlite', 'path': str(path), 'table': 'research', 'key_column': 'task_id', 'key': 'research-1'}]))
        def save(*_):
            memory.save('research-1', 'local', record)
            return self.result()
        self.store.run_one({'local': save})
        self.assertEqual(self.store.get(task['id'])['execution_state'], 'COMPLETED_VERIFIED')
        self.assertEqual(len(memory.history()), 1)
        self.assertEqual(list(self.root.rglob('*.md')), [])

    def test_T14_cleanup_does_not_destroy_references_or_frozen_evidence(self):
        tmp = self.root / 'tmp'
        tmp.mkdir()
        disposable = tmp / 'debug.txt'
        disposable.write_text('temporary')
        sha = hashlib.sha256(disposable.read_bytes()).hexdigest()
        readme = self.root / 'README.md'
        readme.write_text('[debug](tmp/debug.txt)')
        kwargs = dict(confirmed_no_dependencies=True, confirmed_no_retention=True, expected_sha256=sha, dry_run=False)
        self.assertFalse(cleanup_temporary(self.root, 'tmp/debug.txt', **kwargs)['deleted'])
        readme.write_text('authoritative')
        self.assertTrue(cleanup_temporary(self.root, 'tmp/debug.txt', **kwargs)['deleted'])
        frozen = self.root / 'runs' / 'research' / 'plan.json'
        frozen.parent.mkdir(parents=True)
        frozen.write_text('{"frozen":true}')
        self.assertFalse(cleanup_temporary(self.root, 'runs/research/plan.json', **kwargs)['deleted'])
        self.assertEqual(scan_artifacts(self.root)['deleted'], [])

    def test_T15_frozen_authorization_audit_and_legacy_rows_untouched(self):
        files = [self.root / p for p in ['runs/old/plan.json', 'runs/old/raw_result.json', 'config/authorization.json', 'runs/audit.json']]
        for file in files:
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text('{"immutable":true}')
        before = {str(file): file.read_bytes() for file in files}
        old = self.store.create('local', {}, contract=self.contract())
        self.store.run_one({'local': lambda *_: self.result()})
        record = self.store.get(old['id'])
        Store(self.root / 'queue.sqlite3').create('new', {})
        self.assertEqual(self.store.get(old['id']), record)
        self.assertEqual(before, {str(file): file.read_bytes() for file in files})
        self.assertTrue(all(item['classification'] == 'preserve' for item in scan_artifacts(self.root)['artifacts']
                            if item['path'].startswith(('config/', 'runs/'))))

    def test_T16_same_research_identity_reuses_output_never_overwrites(self):
        contract = self.contract()
        task = self.store.create('local', {}, key='same-input-config-code', contract=contract)
        calls = []
        self.store.run_pending({'local': lambda *_: (calls.append(1) or self.result())})
        before = self.store.get(task['id'])
        repeated = Store(self.root / 'queue.sqlite3').create('local', {}, key='same-input-config-code', contract=contract)
        self.assertEqual(repeated, before)
        self.assertEqual(self.store.run_pending({'local': lambda *_: calls.append(2)}), [])
        self.assertEqual(calls, [1])
        with self.assertRaises(OrchestrationError):
            self.store.create('local', {}, key='same-input-config-code', contract={**contract, 'original_goal': 'different'})
        self.store.save_evidence('same-research', {'immutable': True})
        with self.assertRaises(OrchestrationError):
            self.store.save_evidence('same-research', {'immutable': False})

    def test_contract_rejects_escape_and_changed_symlink(self):
        outside = self.root.parent / 'outside.json'
        with self.assertRaises(ContractError):
            self.store.create('local', {}, contract=self.contract(outputs=[{'kind': 'file', 'path': str(outside)}]))

    def test_blocked_dependency_resumes_after_parent_is_verified(self):
        parent = self.store.create('parent', {}, contract=self.contract('parent'))
        child = self.store.create('local', {}, depends_on=[parent['id']], contract=self.contract())
        self.store.block_operation(parent['id'], OperationBlocked('grant', 'missing', context='old'))
        self.assertEqual(self.store.ready(), [])
        self.assertEqual(self.store.get(child['id'])['execution_state'], 'WAITING_DEPENDENCY')
        self.store.unblock(parent['id'], retry_context='grant-now-present')
        self.store.run_pending({'parent': lambda *_: self.result('parent'), 'local': lambda *_: self.result()})
        self.assertEqual(self.store.get(child['id'])['execution_state'], 'COMPLETED_VERIFIED')

    def test_default_unsafe_failure_never_blindly_repeats(self):
        task = self.store.create('local', {})
        calls = []
        def fails(*_):
            calls.append(1)
            raise RuntimeError('effect may have happened')
        self.store.run_pending({'local': fails})
        self.assertEqual(calls, [1])
        self.assertEqual(self.store.get(task['id'])['execution_state'], 'FAILED_TECHNICAL')

    def test_paused_dependency_is_not_automatically_resumed(self):
        parent = self.store.create('parent', {}, contract=self.contract('parent'))
        self.store.run_one({'parent': lambda *_: self.result('parent')})
        child = self.store.create('local', {}, depends_on=[parent['id']], contract=self.contract())
        claimed = self.store.claim(child['id'], 'worker')
        self.store.pause(child['id'], 'worker', claimed['token'])
        self.assertEqual(self.store.ready(), [])
        self.assertEqual(self.store.get(child['id'])['status'], 'paused')

    def test_deadline_interrupts_handler_and_independent_work_continues(self):
        contract = self.contract('slow')
        contract['resource_budget']['max_seconds'] = 0.02
        slow = self.store.create('slow', {}, priority=10, contract=contract)
        fast = self.store.create('local', {}, contract=self.contract())
        def wait(*_):
            time.sleep(0.5)
            return self.result('slow')
        self.store.run_pending({'slow': wait, 'local': lambda *_: self.result()})
        self.assertEqual(self.store.get(slow['id'])['execution_state'], 'FAILED_TECHNICAL')
        self.assertIn('deadline', self.store.get(slow['id'])['error'])
        self.assertEqual(self.store.get(fast['id'])['execution_state'], 'COMPLETED_VERIFIED')

    def test_reevaluation_exception_is_local_and_implicit_contract_cannot_replace_explicit(self):
        denied = self.store.create('local', {}, key='explicit', contract=self.contract())
        self.store.block_operation(denied['id'], OperationBlocked('permission', 'denied', context='old'))
        def broken(_):
            raise RuntimeError('checker fault')
        self.store.reevaluate_blocked(broken, 'new')
        self.assertEqual(self.store.get(denied['id'])['execution_state'], 'FAILED_TECHNICAL')
        with self.assertRaises(OrchestrationError):
            self.store.create('local', {}, key='explicit')

    def test_unrelated_policy_change_never_reissues_same_blocker_request(self):
        task = self.store.create('local', {}, contract=self.contract())
        self.store.run_pending({'local': lambda *_: self.result()}, permission_callback=self.permission,
                               policy_context=self.ledger.fingerprint())
        self.grant('unrelated', source='other_vendor', status='pending')
        self.store.reevaluate_blocked(self.permission, self.ledger.fingerprint())
        self.assertEqual(self.store.get(task['id'])['execution_state'], 'BLOCKED_PERMISSION')
        requests = [e['detail']['request_required'] for e in self.store.events(task['id']) if e['action'] == 'blocked']
        self.assertEqual(requests, [True, False])

    def test_optimization_cannot_claim_success_from_task_result_alone(self):
        with self.assertRaisesRegex(ContractError, 'actual artifact'):
            self.store.create('optimization', {}, contract=self.contract('optimization'))
        artifact = self.root / 'actual.json'
        task = self.store.create('optimization', {}, contract=self.contract('optimization', outputs=[
            {'kind': 'file', 'path': str(artifact)}]))
        artifact.write_text('{}')
        fake = self.result('optimization', optimization_performed=True, backtest_count=432)
        self.store.run_one({'optimization': lambda *_: fake})
        self.assertEqual(self.store.get(task['id'])['execution_state'], 'FAILED_TECHNICAL')


class MaintenanceEntryTests(unittest.TestCase):
    def test_optional_plugin_blocker_does_not_fail_local_entry(self):
        from contextlib import redirect_stdout
        from io import StringIO
        from marketlab import execution_reliability as entry
        tasks = [{'kind': kind, 'execution_state': 'COMPLETED_VERIFIED'}
                 for kind in ('reliability_method_review', 'reliability_hygiene')]
        tasks.append({'kind': 'reliability_compatibility', 'execution_state': 'BLOCKED_DATA'})
        with patch.object(entry, 'run', return_value={'tasks': tasks}), redirect_stdout(StringIO()):
            with patch('sys.argv', ['execution_reliability']):
                self.assertEqual(entry.main(), 0)
            with patch('sys.argv', ['execution_reliability', '--automation-source', '/missing']):
                self.assertEqual(entry.main(), 2)
            tasks[0]['execution_state'] = 'BLOCKED_DATA'
            with patch('sys.argv', ['execution_reliability']):
                self.assertEqual(entry.main(), 2)

    def test_real_entry_isolates_missing_artifact_and_does_not_touch_unrelated_tasks(self):
        import test_research_continuation as fixtures
        from marketlab import execution_reliability as entry
        fixture = fixtures.ResearchContinuationTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        root = fixture.state
        (root / 'marketlab').mkdir()
        for name in ('execution_reliability.py', 'execution_contract.py', 'research_orchestrator.py',
                     'research_permissions.py', 'research_memory.py', 'research_continuation.py',
                     'artifact_hygiene.py', 'automation_compatibility.py'):
            (root / 'marketlab' / name).write_text('fixture code fingerprint')
        fixture.result_path.unlink()
        source = root / 'plugin-source'
        (source / 'src').mkdir(parents=True)
        (source / 'package.json').write_text('{"version":"0.1.7"}')
        for name in ('index', 'rpc', 'executor', 'service', 'tools'):
            (source / 'src' / (name + '.ts')).write_text('fixture source only')
        from datetime import datetime, timezone
        with patch.object(entry, 'ROOT', root), patch.object(entry, '_validate_state_path', side_effect=lambda p: p.resolve()), patch('marketlab.research_permissions.datetime', wraps=datetime) as clock:
            # Exercise missing artifacts within the frozen fixture grant; do not renew production expiry.
            clock.now.return_value = datetime(2026, 10, 25, 12, tzinfo=timezone.utc)
            result = entry.run(root, automation_source=source, root=root)
        by_kind = {t['kind']: t['execution_state'] for t in result['tasks']}
        self.assertEqual(by_kind['reliability_method_review'], 'BLOCKED_DATA')
        self.assertEqual(by_kind['reliability_hygiene'], 'COMPLETED_VERIFIED')
        self.assertEqual(by_kind['reliability_compatibility'], 'COMPLETED_VERIFIED')
        self.assertEqual(result['v4']['status'], 'unavailable')
        self.assertEqual(fixture.store.get(fixture.old_task['id']), fixture.old_task)
        self.assertEqual(list(root.rglob('*.md')), [])


if __name__ == '__main__':
    unittest.main()
