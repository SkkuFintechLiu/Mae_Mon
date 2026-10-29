"""Finite multi-family continuation; no new authorization or market execution."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from marketlab import autonomous_supervisor as supervisor
from marketlab.research_orchestrator import Store


class SupervisorTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.storage = SimpleNamespace(queue_path=root / 'queue.sqlite3', verify=lambda: None)
        self.store = Store(self.storage.queue_path)

    def test_status_is_read_only_and_reports_budget_blocker(self):
        self.store.create('volatility_state_development_experiment', {'calls': 36}, key='vol:budget')
        from marketlab.execution_contract import OperationBlocked
        task = self.store.list_tasks()[0]
        self.store.block_operation(task['id'], OperationBlocked('budget_required', '36 calls not authorized', state='BLOCKED_PERMISSION'))
        result = supervisor.status(self.storage)
        self.assertFalse(result['paused'])
        self.assertEqual(result['tasks_by_type']['volatility_state_development_experiment']['BLOCKED_PERMISSION'], 1)
        self.assertFalse(result['new_market_budget_granted_by_supervisor'])
        self.assertFalse((self.storage.queue_path.parent / 'supervisor_state.json').exists())

    def test_offline_family_continues_after_budget_block_and_stops_once_idle(self):
        sequence = [
            {'operation': 'volatility_to_trend', 'executed_now': 3, 'new_market_backtests': 0,
             'next_executable_task': {'name': 'trend_persistence_experiment_freeze'}},
            {'operation': 'trend_freeze', 'executed_now': 1, 'new_market_backtests': 0,
             'next_executable_task': None},
            {'operation': 'already_done', 'executed_now': 0, 'new_market_backtests': 0,
             'next_executable_task': None},
        ]
        with patch('marketlab.family_research.run_family_research', side_effect=sequence) as director:
            outcome = supervisor.run(self.storage, max_tasks=8, max_minutes=1)
        self.assertEqual(director.call_count, 3)
        self.assertEqual(outcome['executed_now'], 4)
        self.assertEqual(outcome['new_market_backtests'], 0)
        self.assertEqual(outcome['status'], 'NO_ELIGIBLE_OFFLINE_TASK')

    def test_pause_is_persistent_and_no_handler_runs(self):
        supervisor.set_paused(self.storage, True)
        self.assertTrue(supervisor.paused(self.storage))
        with patch('marketlab.family_research.run_family_research') as director:
            self.assertEqual(supervisor.run(self.storage)['status'], 'PAUSED')
            director.assert_not_called()
        supervisor.set_paused(self.storage, False)
        self.assertFalse(supervisor.paused(self.storage))

    def test_limits_and_invalid_receipts_fail_closed(self):
        for bad in (0, -1, True, 101):
            with self.assertRaises(ValueError):
                supervisor.run(self.storage, max_tasks=bad)
        for bad in (0, -1, True, 1500):
            with self.assertRaises(ValueError):
                supervisor.run(self.storage, max_minutes=bad)
        with patch('marketlab.family_research.run_family_research', return_value={'executed_now': 1, 'new_market_backtests': 1}):
            with self.assertRaises(ValueError):
                supervisor.run(self.storage, max_tasks=1)
        with patch('marketlab.family_research.run_family_research', return_value={'executed_now': 9, 'new_market_backtests': 0}):
            with self.assertRaises(ValueError):
                supervisor.run(self.storage, max_tasks=2)

    def test_unapproved_policy_does_not_block_other_families(self):
        self.store.create('policy_optimization_hypothesis', {'fixture': True}, key='policy-pending',
            contract={'original_goal': 'fixture pending optimization', 'required_operations': ['optimization'],
                'allowed_tools': ['handler:policy_optimization_hypothesis'],
                'paths': {'read': [], 'write': [str(self.storage.queue_path.parent)]},
                'authorization': {'basis': 'fixture only'},
                'expected_outputs': [{'kind': 'file', 'path': str(self.storage.queue_path.parent / 'frozen.json')}],
                'assertions': [{'field': 'backtest_count', 'equals': 18}],
                'resource_budget': {'max_operations': 18, 'max_seconds': 300},
                'completion_condition': 'fixture artifact', 'stop_conditions': ['permission_denied']})
        with patch('marketlab.policy_optimization._configuration', return_value=(None, None, None, {'allowed': False})), \
             patch('marketlab.policy_optimization.optimize') as optimize, \
             patch('marketlab.family_research.run_family_research', side_effect=[
                 {'operation': 'trend_prototype', 'executed_now': 1, 'new_market_backtests': 0},
                 {'operation': 'idle', 'executed_now': 0, 'new_market_backtests': 0}]):
            result = supervisor.run(self.storage, max_tasks=3, max_minutes=1)
        optimize.assert_not_called()
        self.assertEqual(result['executed_now'], 1)
        self.assertEqual(result['new_market_backtests'], 0)
        self.assertEqual(result['cycles'][0]['state'], 'BLOCKED_PERMISSION')

    def test_completed_bound_policy_is_not_replayed(self):
        with patch('marketlab.policy_optimization._configuration') as gate, \
             patch('marketlab.family_research.run_family_research', return_value={
                 'operation': 'idle', 'executed_now': 0, 'new_market_backtests': 0}):
            result = supervisor.run(self.storage, max_tasks=1, max_minutes=1)
        gate.assert_not_called()
        self.assertEqual(result['new_market_backtests'], 0)

    def test_serve_is_bounded_and_does_not_install_daemon(self):
        moments = iter((0, 1, 1, 2, 8, 9, 9, 12))
        with patch.object(supervisor, 'run', return_value={'status': 'NO_ELIGIBLE_OFFLINE_TASK', 'executed_now': 0, 'new_market_backtests': 0}) as loop:
            # A zero-work polling service can wake again; clock and sleep are deterministic.
            result = supervisor.serve(self.storage, interval_seconds=5, max_minutes=0.1,
                                      clock=lambda: next(moments), sleep=lambda _: None)
        self.assertEqual(result['new_market_backtests'], 0)
        self.assertFalse(result['background_scheduler_deployed'])
        self.assertGreaterEqual(loop.call_count, 1)


if __name__ == '__main__':
    unittest.main()
