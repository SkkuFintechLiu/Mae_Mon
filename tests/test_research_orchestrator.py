import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from marketlab.research_orchestrator import OrchestrationError, Store


class OrchestratorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'research.sqlite3'
        self.store = Store(self.path)

    def test_dependencies_priority_idempotency_and_audit(self):
        parent = self.store.create('plan', {}, key='plan', priority=-1)
        child = self.store.create('review', {}, key='review', depends_on=[parent['id']], priority=10)
        independent = self.store.create('audit', {'x': 1}, key='audit', priority=2)
        self.assertEqual(self.store.create('plan', {}, key='plan', priority=-1)['id'], parent['id'])
        with self.assertRaisesRegex(OrchestrationError, 'idempotency'):
            self.store.create('plan', {'different': True}, key='plan')
        with self.assertRaisesRegex(OrchestrationError, 'dependency'):
            self.store.create('invalid', {}, depends_on=['missing'])
        with self.assertRaises(OrchestrationError):
            self.store.create('invalid', {}, depends_on=[{}])
        self.assertEqual([row['id'] for row in self.store.next_ready()], [independent['id'], parent['id']])
        self.assertEqual(self.store.run_one({'audit': lambda name, data, checkpoint: {'ok': data['x']}},
                                            selector=lambda tasks: independent['id'])['status'], 'completed')
        self.assertEqual(self.store.run_one({'plan': lambda *_: {'planned': True}})['status'], 'completed')
        self.assertEqual(self.store.next_ready()[0]['id'], child['id'])
        self.assertEqual([row['action'] for row in self.store.events(parent['id'])],
                         ['created', 'claimed', 'completed'])
        self.assertEqual(len(Store(self.path).list_tasks()), 3)

    def test_permission_denied_blocks_independent_task_then_unblock(self):
        denied = self.store.create('fetch', {}, priority=10)
        allowed = self.store.create('analysis', {}, priority=0)
        called = []
        result = self.store.run_one({'fetch': lambda *_: called.append('fetch'),
                                     'analysis': lambda *_: {'ok': True}},
                                    permission_callback=lambda task: 'no grant' if task['id'] == denied['id'] else True)
        self.assertEqual(result, {'id': allowed['id'], 'kind': 'analysis', 'status': 'completed',
                                  'result': {'ok': True}, 'error': None})
        self.assertEqual(called, [])
        self.assertEqual(self.store.get(denied['id'])['error'], 'no grant')
        self.assertIn('permission_decision', [event['action'] for event in self.store.events(denied['id'])])
        self.store.unblock(denied['id'])
        self.assertEqual(self.store.run_one({'fetch': lambda *_: {'retried': True}},
                                            permission_callback=lambda _: True)['status'], 'completed')
        with self.assertRaises(OrchestrationError):
            self.store.unblock(denied['id'])

    def test_pause_resume_checkpoint_and_bounded_failure(self):
        task = self.store.create('increment', {'value': 2}, max_attempts=1)
        claimed = self.store.claim(task['id'], 'worker')
        self.store.checkpoint(task['id'], 'worker', claimed['token'], {'step': 1})
        self.store.pause(task['id'], 'worker', claimed['token'])
        self.assertEqual(self.store.get(task['id'])['attempts'], 0)
        self.assertEqual(self.store.events(task['id'])[-1]['action'], 'paused')
        self.store.resume(task['id'])
        self.assertEqual(self.store.run_one({'increment': lambda _, data, saved: (
            {'value': data['value'] + saved['step']}, {'step': 2})})['result'], {'value': 3})
        self.assertEqual(Store(self.path).get(task['id'])['checkpoint'], {'step': 2})
        with self.assertRaises(OrchestrationError):
            self.store.finish(task['id'], 'worker', claimed['token'], {'duplicate': True})
        failure = self.store.create('fails', {}, max_attempts=2, retry_safe=True)
        handler = {'fails': lambda *_: (_ for _ in ()).throw(RuntimeError('try again'))}
        self.assertEqual(self.store.run_one(handler)['status'], 'ready')
        self.assertEqual(self.store.run_one(handler)['status'], 'failed')
        self.assertEqual(self.store.get(failure['id'])['attempts'], 2)
        self.assertEqual(self.store.run_one(handler), None)

    def test_handler_interruption_keeps_lease_and_checkpoint(self):
        task = self.store.create('interrupt', {}, max_attempts=2, retry_safe=True)
        def interrupt(*_):
            raise KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            self.store.run_one({'interrupt': interrupt}, lease_seconds=1)
        self.assertEqual(self.store.get(task['id'])['status'], 'running')
        with patch('marketlab.research_orchestrator.time.time',
                   return_value=self.store.get(task['id'])['lease_until'] + 1):
            self.assertEqual(self.store.next_ready()[0]['id'], task['id'])

    def test_interruption_reclaim_fences_stale_worker_and_result(self):
        task = self.store.create('recover', {}, max_attempts=2, retry_safe=True)
        with patch('marketlab.research_orchestrator.time.time', return_value=100):
            first = self.store.claim(task['id'], 'worker', lease_seconds=5)
            self.store.checkpoint(task['id'], 'worker', first['token'], {'saved': 1})
        with patch('marketlab.research_orchestrator.time.time', return_value=106):
            recovered = Store(self.path).claim(task['id'], 'worker', lease_seconds=5)
            self.assertEqual(recovered['checkpoint'], {'saved': 1})
            with self.assertRaisesRegex(OrchestrationError, 'token'):
                self.store.finish(task['id'], 'worker', first['token'], {'duplicate': True})
            self.store.finish(task['id'], 'worker', recovered['token'], {'final': True},
                              receipt={'invoked': True, 'handler': 'recover', 'elapsed_seconds': 0})
        self.assertEqual(self.store.get(task['id'])['result'], {'final': True})
        self.assertEqual([event['action'] for event in self.store.events(task['id'])].count('completed'), 1)
        exhausted = self.store.create('exhausted', {}, max_attempts=1, retry_safe=True)
        with patch('marketlab.research_orchestrator.time.time', return_value=200):
            self.store.claim(exhausted['id'], 'worker', lease_seconds=5)
        with patch('marketlab.research_orchestrator.time.time', return_value=206):
            self.assertEqual(self.store.next_ready(), [])
        self.assertEqual(self.store.get(exhausted['id'])['status'], 'failed')

    def test_block_and_unblock_invalid_transitions_and_failed_dependency(self):
        parent = self.store.create('parent', {}, max_attempts=1)
        child = self.store.create('child', {}, depends_on=[parent['id']])
        self.store.block(parent['id'], 'waiting for explicit grant')
        self.assertEqual(self.store.next_ready(), [])
        self.assertEqual(self.store.get(child['id'])['status'], 'blocked')
        with self.assertRaises(OrchestrationError):
            self.store.block(child['id'], 'again')
        self.store.unblock(parent['id'])
        self.store.unblock(child['id'])
        self.assertEqual(self.store.next_ready()[0]['id'], parent['id'])
