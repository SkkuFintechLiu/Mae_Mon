"""Fixed batch integration uses generated prices and temporary databases, never market files."""
from contextlib import ExitStack, closing
from copy import deepcopy
from datetime import date, timedelta
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from marketlab import family_backtest as runner
from marketlab.family_research import sha
from marketlab.nonbreakout_strategy import SPEC
from marketlab.research_orchestrator import Store
from marketlab.research_permissions import AuthorizationLedger
from marketlab.strategy_registry import StrategyRegistry

PROTOCOL = Path(__file__).resolve().parents[1] / '.marketlab/state/history/artifacts/family_research/33f5775147f0ed4b769ae30afe23f1b1e43a23bdbb2cf7f4df60067b7ac7e110/protocol.json'


class FamilyBacktestTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='synthetic-family-batch-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.storage = SimpleNamespace(root=self.root, source_root=self.root,
            queue_path=self.root/'queue.sqlite3', memory_path=self.root/'memory.sqlite3', verify=lambda: None)
        self.store = Store(self.storage.queue_path)
        self.registry = StrategyRegistry(self.storage.queue_path)
        self.protocol = self.root/'protocol.json'
        protocol = json.loads(PROTOCOL.read_bytes())
        # Synthetic fixtures bind today's engine; never rewrite or reuse a historical market approval.
        protocol['code_fingerprints'] = {name: sha(Path(runner.__file__).with_name(name))
                                         for name in protocol['code_fingerprints']}
        self.protocol.write_text(json.dumps(protocol))
        binding = patch.object(runner, 'PROTOCOL_SHA256', sha(self.protocol))
        binding.start()
        self.addCleanup(binding.stop)
        (self.root/'source').mkdir()
        for name in ('nonbreakout_strategy.py', 'backtest.py'):
            (self.root/'source'/name).write_bytes(Path(runner.__file__).with_name(name).read_bytes())
        self.baseline_plan = self.root/'baseline_plan.json'
        self.baseline_plan.write_text(json.dumps({'fixture_only': True}))
        self.data_hashes = {'510300': 'synthetic300', '510500': 'synthetic500'}
        for sid in (runner.STRATEGY_ID, 'c75dc29bd2a4730c'):
            self.registry.register({'strategy_id': sid, 'parent_strategy_id': None,
                'hypothesis': 'GENERATED FIXTURE ONLY', 'parameters': SPEC if sid == runner.STRATEGY_ID else {},
                'risk_contract': protocol['family']['risk_contract'],
                'evaluation_contract': protocol['family']['evaluation_contract'],
                'provenance': {'plan_path': str(self.protocol if sid == runner.STRATEGY_ID else self.baseline_plan),
                    'plan_sha256': sha(self.protocol if sid == runner.STRATEGY_ID else self.baseline_plan),
                    'result_path': str(self.baseline_plan), 'raw_result_sha256': sha(self.baseline_plan),
                    'code_fingerprints': {'fixture': 'only'}, 'data_sha256': self.data_hashes}})
        self.task = self.store.create(runner.KIND,
            {'strategy_id': runner.STRATEGY_ID, 'protocol_path': str(self.protocol),
             'protocol_sha256': runner.PROTOCOL_SHA256, 'requested_cells': 18}, key='synthetic-family18', max_attempts=1,
            contract={'original_goal': 'Synthetic fixed family integration', 'required_operations': ['optimization'],
                'allowed_tools': ['handler:'+runner.KIND],
                'paths': {'read': [str(self.root)], 'write': [str(self.root)]},
                'authorization': {'basis': 'GENERATED TEST FIXTURES ONLY'},
                'expected_outputs': [{'kind': 'file', 'path': str(self.root/'raw_result.json')}],
                'assertions': [{'field': 'backtest_count', 'equals': 18}, {'field': 'ledger_complete', 'equals': True}],
                'resource_budget': {'max_operations': 18, 'max_seconds': 1800},
                'completion_condition': '18 synthetic cells', 'stop_conditions': ['failure'], 'retry_safe': False})
        self.permission = {'allowed': True, 'authorization_id': 'synthetic-family18', 'performance_use_permitted': True}
        AuthorizationLedger(self.storage.queue_path).record_grant({
            'authorization_id': 'synthetic-family18', 'project': str(self.root), 'source': 'baostock',
            'operation': runner.KIND, 'purpose': 'derived_historical_use', 'basis': 'GENERATED FIXTURE ONLY',
            'paths': [str(self.root)], 'valid_from': '2000-01-01', 'valid_until': '2099-01-01',
            'max_backtests': 18, 'task_id': self.task['id'], 'protocol_sha256': runner.PROTOCOL_SHA256,
            'no_grid_no_retry_no_retune': True})
        self.rows = []
        for year in range(2018, 2022):
            for i in range(160):
                close = 96. if i % 30 == 20 else 100. + i % 2
                self.rows.append({'date': (date(year, 1, 1)+timedelta(days=i)).isoformat(),
                    'open': close, 'close': close, 'high': close+.5, 'low': close-.5, 'volume': 10000})

    def run_fixture(self, *, allowed=True):
        bars = {s: [{**b, 'symbol': s} for b in self.rows] for s in runner.SCOPE['symbols']}
        with ExitStack() as stack:
            stack.enter_context(patch.object(runner, '_permission', return_value=self.permission if allowed else {'allowed': False, 'reason': 'fixture_denied'}))
            stack.enter_context(patch.object(runner, 'PermissionManager', return_value=SimpleNamespace()))
            self.loader = stack.enter_context(patch.object(runner.v4, '_load_development_data', return_value=(bars, {'synthetic_only': True})))
            return runner.run_family_backtest(data_root=self.root/'never-read-market-data', storage=self.storage)

    def test_exact18_ledgers_and_no_duplicate_on_new_call(self):
        result = self.run_fixture()
        self.assertNotEqual(result['status'], 'FAILED_TECHNICAL', result)
        self.assertEqual(result['backtest_count'], 18)
        self.assertEqual(self.store.get(self.task['id'])['execution_state'], 'COMPLETED_VERIFIED')
        raw = json.loads(Path(result['raw_result_path']).read_bytes())
        self.assertEqual(len(raw['cells']), 18)
        self.assertTrue(all(c['ledger_complete'] for c in raw['cells']))
        self.assertGreater(sum(len(c['trades']) for c in raw['cells']), 0)
        self.assertEqual(runner._counts(self.store, self.task['id']), {'reserved': 18, 'done': 18, 'uncertain': 0})
        again = self.run_fixture()
        self.assertTrue(again['reused'])
        self.assertEqual(again['actual_new_backtests'], 0)
        self.assertEqual(self.loader.call_count, 0)
        self.assertEqual(len(self.registry.family_evaluations(runner.STRATEGY_ID)), 1)
        self.assertEqual(self.store.get(self.task['id'])['attempts'], 1)

    def test_missing_permission_precedes_market_access(self):
        result = self.run_fixture(allowed=False)
        self.assertEqual(result['status'], 'BLOCKED_PERMISSION')
        self.assertEqual(self.loader.call_count, 0)
        self.assertEqual(self.store.get(self.task['id'])['attempts'], 0)
        self.assertEqual(runner._counts(self.store, self.task['id'])['reserved'], 0)

    def test_unknown_first_effect_is_reserved_and_never_replayed(self):
        with patch.object(runner, '_cell', side_effect=RuntimeError('synthetic interrupted effect')) as cell:
            failed = self.run_fixture()
            self.assertEqual(failed['status'], 'FAILED_TECHNICAL')
            self.assertEqual(failed['actual_new_backtests'], 0)
            self.assertEqual(failed['reserved_cells'], 1)
            self.assertEqual(failed['uncertain_cells'], 1)
            again = self.run_fixture()
            self.assertEqual(again['status'], 'BLOCKED_RECONCILIATION')
            self.assertEqual(cell.call_count, 1)

    def test_raw_trade_tampering_cannot_promote_registry(self):
        result = self.run_fixture()
        raw = json.loads(Path(result['raw_result_path']).read_bytes())
        raw['evaluation']['status'] = 'DEVELOPMENT_SUPPORT' if raw['evaluation']['status'] != 'DEVELOPMENT_SUPPORT' else 'REJECTED'
        Path(result['raw_result_path']).write_text(json.dumps(raw))
        with self.assertRaises(ValueError):
            self.registry.record_family_evaluation(runner.STRATEGY_ID, result)

    def test_protocol_or_current_engine_cannot_be_substituted(self):
        with patch.object(runner, 'PROTOCOL_SHA256', '0'*64):
            with self.assertRaises(ValueError):
                self.run_fixture()
        self.assertEqual(self.store.get(self.task['id'])['attempts'], 0)

    def test_cached_result_uses_retained_source_not_current_engine(self):
        self.run_fixture()
        live_engine = Path(runner.__file__).with_name('backtest.py')
        with patch.object(runner, 'sha', side_effect=lambda p: '0'*64 if Path(p) == live_engine else sha(p)):
            cached = self.run_fixture()
        self.assertTrue(cached['reused'])
        self.assertEqual(cached['actual_new_backtests'], 0)
        self.assertEqual(self.loader.call_count, 0)
        self.assertEqual(self.store.get(self.task['id'])['attempts'], 1)

    def test_unexecuted_approval_still_rejects_a_changed_current_engine(self):
        live_engine = Path(runner.__file__).with_name('backtest.py')
        with patch.object(runner, 'sha', side_effect=lambda p: '0'*64 if Path(p) == live_engine else sha(p)):
            with self.assertRaises(ValueError):
                self.run_fixture()
        self.assertEqual(self.store.get(self.task['id'])['attempts'], 0)

    def test_pure_gate_has_sample_precedence_and_risk_ceiling(self):
        scenario = {'mean_fold_return': .01, 'worst_fold_drawdown': .03,
            'minimum_fold_round_trips': 0, 'round_trips_by_symbol': {'sh.510300': 3, 'sh.510500': 0}}
        with patch.object(runner, '_summaries', return_value={'primary': scenario}):
            self.assertEqual(runner.evaluate_cells([])['status'], 'INCONCLUSIVE')
            scenario['worst_fold_drawdown'] = .11
            self.assertEqual(runner.evaluate_cells([])['status'], 'REJECTED')
            scenario.update(worst_fold_drawdown=.03, minimum_fold_round_trips=1,
                round_trips_by_symbol={'sh.510300': 3, 'sh.510500': 3})
            self.assertEqual(runner.evaluate_cells([])['status'], 'DEVELOPMENT_SUPPORT')
            scenario['mean_fold_return'] = 0
            self.assertEqual(runner.evaluate_cells([])['status'], 'REJECTED')


if __name__ == '__main__':
    unittest.main()
