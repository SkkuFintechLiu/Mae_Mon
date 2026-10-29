"""Runner integration: production denied gate, otherwise generated OHLC/temp databases only."""
from contextlib import ExitStack, closing
from copy import deepcopy
from datetime import date, timedelta
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from marketlab import policy_optimization as runner
from marketlab.backtest import run_backtest
from marketlab.optimization_adapters import _SCENARIOS
from marketlab.research_mechanisms import signals
from marketlab.research_memory import ResearchMemory
from marketlab.research_orchestrator import Store
from marketlab.strategy_registry import StrategyRegistry

ROOT = Path(__file__).resolve().parents[1]
FROZEN_HYPOTHESES = ROOT / '.marketlab/state' / runner.PREREGISTRATION


def generated_bars():
    rows = []
    for year in range(2018, 2022):
        # Generated price cycles have both persistent moves and a flat terminal tail.
        for index in range(120):
            close = 100 + index * 0.3 if index < 75 else 122.2 - (index - 74) * 0.8 if index < 100 else 102.2
            rows.append({'date': (date(year, 1, 1) + timedelta(days=index)).isoformat(),
                         'open': close, 'high': close + 1, 'low': close - 1, 'close': close, 'volume': 10000})
    return rows


def control_cell(rows, mechanism, scenario, symbol, year):
    bars = [bar for bar in rows if bar['date'] <= year + '-12-31']
    start = year + '-01-01'
    if mechanism == 'breakout_only':
        entries = [i >= 20 and bar['date'] >= start and bar['close'] > max(p['close'] for p in bars[i - 20:i])
                   for i, bar in enumerate(bars)]
    else:
        entries = signals(bars, 'momentum_hysteresis', evaluation_start=start)
    delay = scenario['extra_entry_delay_sessions']
    entries = [entries[i - delay] if i >= delay else False for i in range(len(entries))]
    result = run_backtest(bars, {'slippage_bps': scenario['slippage_bps']}, evaluation_start=start, entry_signals=entries)
    metrics = result['metrics']
    return {'effect_key': f'{mechanism}:{scenario["id"]}:{symbol}:{year}', 'strategy_id': mechanism,
            'mechanism': mechanism, 'scenario': scenario['id'], 'symbol': symbol, 'fold': year,
            'execution': {'performed': True, 'engine': 'marketlab.backtest.run_backtest'}, 'trades': result['trades'],
            'metrics': {'validation_window': [start, year + '-12-31'], 'round_trips': len(result['trades']),
                        'price_return': result['equity'][-1]['equity'] / 100000 - 1,
                        'max_drawdown': metrics['max_drawdown'], 'total_cost': metrics['total_cost'],
                        'gross_turnover': sum(t['quantity'] * (t['entry_reference_price'] + t['exit_reference_price']) for t in result['trades']) / 100000}}


class PolicyOptimizationTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(prefix='policy-optimization-test-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.work = self.root / 'isolated-work'
        self.work.mkdir()
        self.storage = SimpleNamespace(root=self.work, queue_path=self.work / 'queue.sqlite3', memory_path=self.work / 'memory.sqlite3')
        # Route indirect StorageManager construction away from the actual project settings too.
        config = self.write_json('storage.json', {'schema_version': 1, 'project_id': 'synthetic-policy-tests',
            'source_root': str(self.root / 'source'), 'state_root': str(self.root / 'managed-state'),
            'backup_root': str(self.root / 'backups'), 'inventory_path': str(self.root / 'backups/inventory.json'),
            'active_namespace': 'synthetic', 'backup_interval_seconds': 3600})
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch('marketlab.storage.DEFAULT_CONFIG', config))
        self.stack.enter_context(patch.object(runner, 'StorageManager', return_value=self.storage))
        self.registry = StrategyRegistry(self.storage.queue_path)
        self.store = Store(self.storage.queue_path)
        self.document = json.loads(FROZEN_HYPOTHESES.read_bytes())
        self.rows = generated_bars()

    def write_json(self, relative, value):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value, sort_keys=True, indent=2) + '\n')
        return path

    def seed_candidates(self, document, preregistration_hash):
        with closing(sqlite3.connect(self.storage.queue_path)) as db, db:
            for hypothesis in document['hypotheses']:
                sid = 'synthetic:' + hypothesis['name']
                record = {'candidate_id': sid, 'strategy_id': sid, 'status': 'CANDIDATE',
                          'hypothesis': hypothesis, 'parameters': {'structure': hypothesis['name']},
                          'risk_contract': hypothesis['risk_contract'], 'evaluation_contract': hypothesis['evaluation_contract'],
                          'provenance': {'plan_sha256': preregistration_hash, 'raw_result_sha256': document['source_raw_result_sha256']}}
                db.execute('INSERT INTO strategy_registry(candidate_id,record) VALUES(?,?)', (sid, json.dumps(record)))

    def setup_enabled(self):
        scenarios = list(_SCENARIOS.values())
        controls = [control_cell(self.rows, mechanism, scenario, symbol, year)
                    for mechanism in ('breakout_only', 'momentum_hysteresis') for scenario in scenarios
                    for symbol in ('sh.510300', 'sh.510500') for year in ('2019', '2020', '2021')]
        # Frozen controls are mocked artifacts, never actual historical receipts.
        fillers = [{**deepcopy(cell), 'mechanism': 'synthetic-unused-control',
                    'effect_key': 'unused:' + cell['effect_key']} for cell in controls]
        source = self.write_json('synthetic/source_raw.json', {'backtest_count': 72, 'successful_backtests': 72, 'cells': controls + fillers})
        diagnostic = self.write_json('synthetic/diagnostic.json', {'source_raw_result_path': str(source)})
        plan = self.write_json('synthetic/baseline_plan.json', {'synthetic_only': True})
        baseline_result = self.write_json('synthetic/baseline_result.json', {'synthetic_only': True})
        document = deepcopy(self.document)
        document.update(source_raw_result_sha256=runner._sha(source), source_diagnostic_path=str(diagnostic),
                        source_diagnostic_sha256=runner._sha(diagnostic), data_sha256={'generated_ohlc': runner._key(self.rows)})
        for hypothesis in document['hypotheses']:
            hypothesis['source_raw_result_sha256'] = runner._sha(source)
        frozen = self.write_json('isolated-work/' + runner.PREREGISTRATION, document)
        frozen_hash = runner._sha(frozen)
        self.seed_candidates(document, frozen_hash)
        baseline = {'candidate_id': runner.BASELINE, 'strategy_id': runner.BASELINE, 'status': 'BASELINE',
                    'provenance': {'plan_path': str(plan), 'plan_sha256': runner._sha(plan), 'result_path': str(baseline_result)}}
        with closing(sqlite3.connect(self.storage.queue_path)) as db, db:
            db.execute('INSERT INTO strategy_registry(candidate_id,record) VALUES(?,?)', (runner.BASELINE, json.dumps(baseline)))
        policy = json.loads(runner.POLICY.read_bytes())
        policy.update(confirmed_by_user=True, confirmed_at='synthetic-test-only')
        policy_path = self.write_json('synthetic/policy.json', policy)
        authorization = self.write_json('synthetic/authorization.json', {'optimization': True})
        consent = self.write_json('synthetic/consent.json', {'synthetic_only': True})
        self.stack.enter_context(patch.object(runner, 'POLICY', policy_path))
        self.stack.enter_context(patch.object(runner, 'AUTHORIZATION', authorization))
        self.stack.enter_context(patch.object(runner, 'DEFAULT_CONSENT', consent))
        self.stack.enter_context(patch.object(runner, 'PREREGISTRATION_SHA256', frozen_hash))
        self.stack.enter_context(patch.object(runner, '_configuration', return_value=(policy, document, document['hypotheses'],
            {'allowed': True, 'blockers': [], 'performance_use_permitted': False})))
        self.stack.enter_context(patch.object(runner, 'PermissionManager', return_value=object()))
        self.loader = self.stack.enter_context(patch.object(runner.v4, '_load_development_data',
            return_value=({'sh.510300': deepcopy(self.rows), 'sh.510500': deepcopy(self.rows)}, {'synthetic_only': True})))
        self.document = document
        return controls

    def test_actual_unconfirmed_and_global_false_gate_persists_receipt_without_execution(self):
        # Exercise production validation on copied disabled declarations, never the live enablement state.
        snapshots = {path: path.read_bytes() for path in (runner.POLICY, runner.AUTHORIZATION, runner.DEFAULT_CONSENT)}
        disabled_policy = json.loads(snapshots[runner.POLICY])
        disabled_authorization = json.loads(snapshots[runner.AUTHORIZATION])
        disabled_policy['confirmed_by_user'] = False
        disabled_authorization['optimization'] = False
        self.stack.enter_context(patch.object(runner, 'POLICY', self.write_json('disabled-policy.json', disabled_policy)))
        self.stack.enter_context(patch.object(runner, 'AUTHORIZATION', self.write_json('disabled-authorization.json', disabled_authorization)))
        frozen = self.storage.root / runner.PREREGISTRATION
        frozen.parent.mkdir(parents=True, exist_ok=True)
        frozen.write_bytes(FROZEN_HYPOTHESES.read_bytes())
        self.seed_candidates(self.document, runner.PREREGISTRATION_SHA256)
        with patch('marketlab.optimization_adapters.run_adapter', side_effect=AssertionError('forbidden adapter')) as adapter, \
             patch('marketlab.optimization_adapters.verify_adapters', side_effect=AssertionError('forbidden verification')) as verify, \
             patch.object(runner.v4, '_load_development_data', side_effect=AssertionError('forbidden market read')) as loader, \
             patch.object(runner, '_cell', side_effect=AssertionError('forbidden cell')) as cell:
            result = runner.optimize(data_root=self.root / 'never-open-market')
        self.assertEqual(result['status'], 'BLOCKED_PERMISSION')
        self.assertIn('policy_not_confirmed', result['blockers'])
        self.assertIn('global_optimization_not_authorized', result['blockers'])
        self.assertEqual(result['actual_new_backtests'], 0)
        self.assertFalse(result['market_data_read'])
        self.assertFalse(result['execution']['performed'])
        self.assertEqual(result['cumulative_trials'], 504)
        for mocked in (adapter, verify, loader, cell):
            mocked.assert_not_called()
        for path, before in snapshots.items():
            self.assertEqual(path.read_bytes(), before)
        for hypothesis in self.document['hypotheses']:
            history = self.registry.optimization_history('synthetic:' + hypothesis['name'])
            self.assertEqual(len(history), 1)
            self.assertEqual(history[0]['status'], 'BLOCKED_PERMISSION')
            self.assertFalse(history[0]['market_data_read'])
        memory = ResearchMemory(self.storage.memory_path).history()
        self.assertEqual(len(memory), 1)
        self.assertEqual(memory[0]['result'], result)
        self.assertEqual(self.store.list_tasks(), [])

    def test_enabled_generated_ohlc_runs_exact_ordered_36_cells_then_reuses_zero(self):
        self.setup_enabled()
        order = []
        real_cell = runner._cell
        def measured(*args):
            order.append((args[1]['parameters']['structure'], args[2]['id'], args[4]['symbol'], args[3]))
            return real_cell(*args)
        with patch.object(runner, '_cell', side_effect=measured):
            result = runner.optimize(data_root=self.root / 'synthetic-only-no-csv')
        self.assertEqual(result['status'], 'CYCLE_COMPLETE', result)
        self.assertEqual(result['actual_new_backtests'], 36)
        expected = [(hyp['name'], scenario['id'], symbol, year) for hyp in self.document['hypotheses']
                    for scenario in hyp['evaluation_contract']['scenarios'] for symbol in ('sh.510300', 'sh.510500')
                    for year in ('2019', '2020', '2021')]
        self.assertEqual(order, expected)
        self.assertEqual(result['prior_frozen_trials'], 504)
        self.assertFalse(result['old_budget_reset'])
        self.assertEqual(result['cumulative_trials'], 540)
        self.assertEqual(result['max_auto_status'], 'DEVELOPMENT_SUPPORT')
        self.loader.assert_called_once()
        for receipt in result['results']:
            self.assertIn(receipt['status'], {'DEVELOPMENT_SUPPORT', 'REJECTED', 'INCONCLUSIVE'})
            self.assertEqual(receipt['actual_new_backtests'], 18)
            self.assertTrue(receipt['ledger_complete'])
            raw = json.loads(Path(receipt['raw_result_path']).read_bytes())
            self.assertEqual(len(raw['cells']), 18)
            for cell in raw['cells']:
                self.assertEqual(len(cell['trade_ledger']), len(cell['trades']))
                self.assertTrue(cell['trade_ledger'], 'generated path must exercise actual trade ledgers')
                for trade in cell['trade_ledger']:
                    self.assertTrue({'original_entry_signal_date', 'actual_entry_date', 'actual_exit_date', 'reason',
                                     'commission', 'slippage', 'mfe_fraction_from_entry_fill', 'mae_fraction_from_entry_fill'} <= trade.keys())
            self.assertEqual(self.store.get(receipt['task_id'])['execution_state'], 'COMPLETED_VERIFIED')
            sid = receipt['strategy_ids'][0]
            self.assertEqual(self.registry.get(sid)['frozen_status'], 'CANDIDATE')
            self.assertIn(self.registry.get(sid)['status'], {'CANDIDATE', 'REJECTED', 'DEVELOPMENT_SUPPORT'})
            self.assertEqual(len(self.registry.optimization_history(sid)), 1)
        self.assertEqual(self.registry.get(runner.BASELINE)['status'], 'BASELINE')
        with closing(sqlite3.connect(self.storage.queue_path)) as db:
            self.assertEqual(db.execute('SELECT state,count(*) FROM execution_effects GROUP BY state').fetchall(), [('done', 36)])
        self.assertEqual(len(ResearchMemory(self.storage.memory_path).history()), 2)
        with patch.object(runner, '_cell', side_effect=AssertionError('no repeated cells')):
            reused = runner.optimize(data_root=self.root / 'synthetic-only-no-csv')
        self.assertEqual(reused['actual_new_backtests'], 0)
        self.assertEqual(reused['cumulative_trials'], 540)
        self.assertTrue(all(item['reused'] for item in reused['results']))
        self.assertEqual(len(self.store.list_tasks()), 2)
        self.assertEqual(len(ResearchMemory(self.storage.memory_path).history()), 2)

    def test_continuation_counts_terminal_close_and_next_baseline_open_exit_cost_once(self):
        daily = [{'date': day, 'intraday_pnl': intraday, 'overnight_pnl': overnight, 'modeled_cost': cost}
                 for day, intraday, overnight, cost in [('2019-01-02', 10.0, 100.0, 1.0),
                                                       ('2019-01-03', 20.0, 3.0, 2.0),
                                                       ('2019-01-04', 30.0, 5.0, 4.0)]]
        candidate = {'metrics': {'validation_window': ['2019-01-01', '2019-01-04']},
                     'trades': [{'entry_date': '2019-01-01', 'exit_date': '2019-01-04',
                                 'forced_liquidation': True, 'exit_commission': 1.0, 'exit_slippage': 3.0}]}
        control = {'trades': [{'entry_date': '2019-01-01', 'exit_date': '2019-01-02', 'reason': 'max_holding_days'}]}
        with patch('marketlab.trade_mechanism_research.reconstruct_ledger', return_value={'daily': daily}):
            terminal, _ = runner._continuation([], candidate, control)
            self.assertEqual(terminal, 61.0)
            candidate['trades'][0]['forced_liquidation'] = False
            control['trades'].append({'entry_date': '2019-01-04', 'exit_date': '2019-01-05', 'reason': 'synthetic_other'})
            until_open, _ = runner._continuation([], candidate, control)
            self.assertEqual(until_open, 31.0)

    def test_failed_prepared_effect_never_retries_after_fingerprint_change(self):
        self.setup_enabled()
        with patch.object(runner, '_cell', side_effect=ValueError('synthetic numerical failure')) as cell:
            first = runner.optimize(data_root=self.root / 'synthetic-only-no-csv')
        self.assertEqual(first['status'], 'FAILED_TECHNICAL', first)
        self.assertEqual(cell.call_count, 1)
        self.assertEqual(first['actual_new_backtests'], 0)
        self.assertEqual(first['reserved_cells'], 1)
        self.assertEqual(first['uncertain_cells'], 1)
        self.assertEqual(first['cumulative_trials'], 504)
        self.assertEqual(first['cumulative_trial_reservation_ceiling'], 505)
        with closing(sqlite3.connect(self.storage.queue_path)) as db:
            self.assertEqual(db.execute('SELECT state FROM execution_effects').fetchall(), [('prepared',)])
        with patch.object(runner, '_fingerprints', return_value={'changed-code': 'f' * 64}), \
             patch.object(runner, '_cell', side_effect=AssertionError('uncertain effect must not rerun')) as retry:
            second = runner.optimize(data_root=self.root / 'synthetic-only-no-csv')
        retry.assert_not_called()
        self.assertEqual(second['status'], 'BLOCKED_RECONCILIATION')
        self.assertEqual(second['actual_new_backtests'], 0)
        self.assertEqual(runner._spent(self.store), 1)
        self.assertEqual(len(self.store.list_tasks()), 1)

    def test_existing_36_effect_budget_cannot_be_reset_by_changed_code(self):
        self.setup_enabled()
        task = self.store.create('synthetic_prior_budget', {'synthetic_only': True}, key='synthetic-prior-budget')
        with closing(sqlite3.connect(self.storage.queue_path)) as db, db:
            db.execute("UPDATE research_tasks SET name='policy_optimization_hypothesis' WHERE id=?", (task['id'],))
            for index in range(36):
                db.execute("INSERT INTO execution_effects(task_id,effect_key,state,result,updated_at) VALUES(?,?,'done','{}',0)",
                           (task['id'], 'synthetic-prior:' + str(index)))
        with patch.object(runner, '_fingerprints', return_value={'changed-code': 'e' * 64}), \
             patch.object(runner, '_cell', side_effect=AssertionError('spent budget must not run')) as cell:
            with self.assertRaisesRegex(ValueError, 'budget exhausted'):
                runner.optimize(data_root=self.root / 'synthetic-only-no-csv')
        cell.assert_not_called()
        self.loader.assert_not_called()
        self.assertEqual(runner._spent(self.store), 36)
        self.assertEqual(len(self.store.list_tasks()), 1)
