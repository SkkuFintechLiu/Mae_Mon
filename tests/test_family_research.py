"""Offline runner tests use generated fixtures and isolated temporary databases only."""
from contextlib import ExitStack, closing
from copy import deepcopy
from datetime import date, timedelta
import json
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from marketlab import family_research as research
from marketlab.research_memory import ResearchMemory
from marketlab.research_orchestrator import Store
from marketlab.strategy_registry import StrategyRegistry


class FamilyResearchTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix='offline-family-tests-')
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.storage = SimpleNamespace(root=self.root, queue_path=self.root / 'queue.sqlite3',
            memory_path=self.root / 'memory.sqlite3', verify=lambda: None)
        self.store = Store(self.storage.queue_path)
        self.memory = ResearchMemory(self.storage.memory_path)
        self.registry = StrategyRegistry(self.storage.queue_path)
        self.plan = self.root / 'plan.json'
        self.plan.write_text(json.dumps({'synthetic_fixture': True}))
        self.context = {'source': {'plan_path': str(self.plan), 'plan_sha256': research.sha(self.plan),
            'result_path': str(self.plan), 'raw_result_sha256': research.sha(self.plan),
            'data_sha256': {'510300': 'fixture-not-market', '510500': 'fixture-not-market'}},
            'empirical': {'verified_trial_count': 540, 'policy_reserved': 36},
            'breakout_decision': {'priority': 'LOW'}, 'knowledge_gaps': ['fixture only']}
        self.rows = [{'date': (date(2018, 1, 1) + timedelta(days=i)).isoformat(),
            'open': 100., 'high': 101., 'low': 99., 'close': 100., 'volume': 10000} for i in range(80)]

    def run_fixture(self, max_tasks=4, *, denied=False):
        bars = {'sh.510300': deepcopy(self.rows), 'sh.510500': deepcopy(self.rows)}
        evidence = {s: {'rows': len(v), 'raw_sha256': 'fixture'} for s, v in bars.items()}
        manager = SimpleNamespace(check=lambda _: {'allowed': not denied})
        with ExitStack() as stack:
            stack.enter_context(patch.object(research, 'analyze_existing', return_value=self.context))
            stack.enter_context(patch.object(research, 'PermissionManager', return_value=manager))
            loader = stack.enter_context(patch.object(research.v4, '_load_development_data', return_value=(bars, evidence)))
            result = research.run_family_research(storage=self.storage, max_tasks=max_tasks)
            self.last_load_count = loader.call_count
            return result

    def test_distinct_family_contracts_and_feasibility_requirements(self):
        families = research.family_catalog()
        self.assertEqual(len(families), 8)
        self.assertEqual(len({f['family'] for f in families}), 8)
        self.assertEqual(len({json.dumps(f['risk_contract'], sort_keys=True) for f in families}), 8)
        self.assertTrue(all(f['epistemic_status'] == 'hypothesis_not_market_evidence' for f in families))
        self.assertIn('auction_depth', families[-1]['required_data'])
        self.assertEqual(families[0]['risk_contract']['entry_cash_fraction'], .30)
        self.assertNotEqual(families[0]['exit'], families[1]['exit'])

    def test_repeated_failure_switches_priority_without_ranking_returns(self):
        families = research.family_catalog()
        self.assertEqual(research.rank_families(families, [])[0]['family'], 'mean_reversion')
        history = [{'result': {'strategy_family': 'mean_reversion', 'status': 'REJECTED'}}]
        ranked = research.rank_families(families, history)
        self.assertEqual(ranked[0]['family'], 'volatility_state')
        self.assertEqual(next(f for f in ranked if f['family'] == 'mean_reversion')['observed_failed_batches'], 1)
        families[2]['missing_data'] = ['daily_ohlc']
        self.assertNotEqual(research.rank_families(families, history)[0]['family'], 'volatility_state')

    def test_nonempty_risk_state_causality_and_validation(self):
        self.assertTrue(research.verify_risk_state()['passed'])
        with self.assertRaises(ValueError):
            research.risk_state_features([dict(self.rows[0], close=float('nan'))])
        features = research.risk_state_features(self.rows)
        self.assertTrue(all(r['next_session_target'] is None for r in features[:20]))
        self.assertEqual(features[-1]['next_session_target'], .30)
        self.assertEqual(features[-1]['known_at_close'], self.rows[-1]['date'])

    def test_finite_resume_persists_real_operation_receipts_and_never_grants_cells(self):
        first = self.run_fixture(max_tasks=3)
        self.assertEqual(first['executed_now'], 3)
        self.assertEqual(first['next_executable_task']['name'], 'risk_state_causal_test')
        self.assertEqual(first['new_market_backtests'], 0)
        self.assertEqual(first['pending_backtest']['state'], 'BLOCKED_PERMISSION')
        strategy = self.registry.get(first['prototype']['strategy_id'])
        self.assertEqual(strategy['status'], 'CANDIDATE')
        self.assertIsNone(strategy['raw_result'])
        self.assertEqual(strategy['provenance']['evidence_role'], 'historical_context_only_not_candidate_performance')
        second = self.run_fixture()
        self.assertEqual(second['executed_now'], 1)
        self.assertEqual(self.last_load_count, 0)
        self.assertFalse(second['scheduler_deployed'])
        self.assertIsNone(second['next_executable_task'])
        self.assertEqual(self.run_fixture()['executed_now'], 0)
        self.assertEqual(len(self.store.list_tasks()), 5)
        self.assertEqual(len(self.store.blockers()), 1)
        for task in self.store.list_tasks():
            if task['name'] != 'family_development_backtest':
                self.assertEqual(task['execution_state'], 'COMPLETED_VERIFIED')
                self.assertTrue(task['verification']['receipt']['invoked'])
                self.assertEqual(task['result']['market_backtest_count'], 0)
        self.assertEqual(len(self.memory.history()), 4)
        feasibility = next(t for t in self.store.list_tasks() if t['name'] == 'family_data_feasibility')['result']
        self.assertTrue(next(f for f in feasibility['families'] if f['family'] == 'mean_reversion')['data_feasible'])
        self.assertFalse(next(f for f in feasibility['families'] if f['family'] == 'execution_liquidity')['data_feasible'])

    def test_data_denial_isolates_operation_and_continues_independent_synthetic_work(self):
        result = self.run_fixture(denied=True)
        self.assertEqual(self.last_load_count, 0)
        states = {t['name']: t['state'] for t in result['tasks']}
        self.assertEqual(states['family_knowledge_learning'], 'COMPLETED_VERIFIED')
        self.assertEqual(states['family_data_feasibility'], 'BLOCKED_PERMISSION')
        self.assertEqual(states['risk_state_causal_test'], 'COMPLETED_VERIFIED')
        self.assertEqual(states['nonbreakout_prototype_test'], 'WAITING_DEPENDENCY')
        self.assertIsNone(result['prototype'])
        self.assertIsNone(result['pending_backtest'])

    def test_invalid_operation_cap_rejected_before_storage_access(self):
        for value in (0, 9, True, 1.5):
            with self.subTest(value=value), self.assertRaises(ValueError):
                research.run_family_research(max_tasks=value, storage=SimpleNamespace())

    def test_cli_director_routes_to_actual_bounded_runner(self):
        from marketlab import research_recovery
        with patch.object(research, 'run_family_research', return_value={'actual': True}) as run:
            self.assertEqual(research_recovery.director(Path('/fixture'), 2), {'actual': True})
        run.assert_called_once_with(data_root=Path('/fixture'), max_tasks=2)


if __name__ == '__main__':
    unittest.main()
