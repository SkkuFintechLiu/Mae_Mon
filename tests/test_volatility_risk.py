import copy
import json
import math
from statistics import stdev
import unittest

from marketlab.volatility_risk import (A7, A8, SPEC, _synthetic_bars,
                                      estimate_volatility, risk_targets,
                                      run_prototype, verify_prototype)


class VolatilityRiskTests(unittest.TestCase):
    def setUp(self):
        self.bars = _synthetic_bars([.003, -.002] * 60)

    def test_exact_twenty_return_sample_sd(self):
        returns = [self.bars[i]['close'] / self.bars[i - 1]['close'] - 1 for i in range(1, 21)]
        self.assertAlmostEqual(estimate_volatility(self.bars, 20), stdev(returns) * math.sqrt(252))
        self.assertIsNone(estimate_volatility(self.bars, 19))
        self.assertIsNone(estimate_volatility(self.bars, 120))

    def test_missing_nonfinite_zero_and_stale_fail_closed(self):
        self.assertIsNone(estimate_volatility([{}] * 21, 20))
        self.assertIsNone(estimate_volatility(_synthetic_bars([0.] * 30), 25))
        self.assertIsNone(estimate_volatility(self.bars, 25, asof='1900-01-01'))
        for value in (None, float('nan'), float('inf'), 0., True):
            changed = copy.deepcopy(self.bars)
            changed[25]['close'] = value
            self.assertIsNone(estimate_volatility(changed, 25))
        changed = copy.deepcopy(self.bars)
        changed[25]['volatility_asof'] = changed[24]['date']
        targets = risk_targets(changed)
        self.assertEqual(targets[25]['target_weight'], 0.)
        self.assertEqual(targets[25]['state'], 'invalid')
        changed = copy.deepcopy(self.bars)
        changed[25]['volume'] = 0
        self.assertEqual(risk_targets(changed)[25]['target_weight'], 0.)

    def test_target_formula_cap_and_bounded_changes(self):
        targets = risk_targets(self.bars)
        self.assertEqual([p['target_weight'] for p in targets[:20]], [0.] * 20)
        self.assertAlmostEqual(targets[-1]['target_weight'], .3)
        for i, point in enumerate(targets):
            self.assertLessEqual(point['target_weight'], .3)
            if i:
                change = point['target_weight'] - targets[i - 1]['target_weight']
                self.assertLessEqual(change, .02 + 1e-12)
                if point['state'] != 'invalid':
                    self.assertGreaterEqual(change, -.10 - 1e-12)
        bars = _synthetic_bars([.025, -.025] * 70)
        targets = risk_targets(bars)
        self.assertAlmostEqual(targets[-1]['target_weight'], min(.3, .1 / targets[-1]['annualized_volatility']), delta=.01)

    def test_shock_hysteresis_and_confirmed_bounded_recovery(self):
        bars = _synthetic_bars([.003, -.002] * 35 + [-.08] + [.003, -.002] * 60)
        targets = risk_targets(bars)
        self.assertEqual(targets[70]['state'], 'shock')
        self.assertAlmostEqual(targets[69]['target_weight'] - targets[70]['target_weight'], .1)
        self.assertLessEqual(targets[72]['target_weight'], .05 + 1e-12)
        self.assertAlmostEqual(targets[73]['target_weight'], .07)
        recovered = [i for i, p in enumerate(targets[71:], 71) if p['reason'] == 'confirmed_recovery']
        self.assertTrue(recovered)
        self.assertGreaterEqual(targets[recovered[0]]['recovery_confirmations'], 3)
        self.assertLessEqual(targets[recovered[0]]['target_weight'] - targets[recovered[0] - 1]['target_weight'], .02 + 1e-12)
        self.assertAlmostEqual(targets[-1]['target_weight'], .3)

    def test_fixed_control_same_ramp_engine_cost_and_start(self):
        start = self.bars[50]['date']
        result = run_prototype(self.bars, {'slippage_bps': 8}, execution_delay=2, evaluation_start=start)
        risk, fixed = result['risk'], result['fixed_control']
        self.assertEqual(risk['config'], fixed['config'])
        self.assertEqual(risk['execution_delay'], fixed['execution_delay'])
        self.assertEqual(risk['daily'], fixed['daily'])
        self.assertTrue(all(p['quantity'] == 0 for p in risk['daily'][:52]))
        self.assertEqual(result['first_signal_index'], 20)
        self.assertEqual(result['first_valid_estimate_index'], 20)
        self.assertEqual(result['comparison']['foregone_profit'], 0)
        result = run_prototype(self.bars)
        self.assertEqual(result['risk']['daily'], result['fixed_control']['daily'])

    def test_zero_dispersion_rally_control_never_waits_for_valid_volatility(self):
        bars = _synthetic_bars([.01] * 100)
        result = run_prototype(bars)
        self.assertEqual(result['first_signal_index'], 20)
        self.assertIsNone(result['first_valid_estimate_index'])
        self.assertNotIn('first_estimate_index', result)
        self.assertEqual(result['risk']['metrics']['mean_exposure'], 0)
        self.assertGreater(result['fixed_control']['metrics']['mean_exposure'], 0)
        self.assertGreater(result['comparison']['foregone_profit'], 0)
        self.assertEqual(result['fixed_control']['adjustment_fills'][0]['signal_index'], 20)
        self.assertEqual(result['by_risk_state']['cash_warmup']['sessions'], 21)
        self.assertEqual(result['by_risk_state']['invalid']['sessions'], len(bars) - 21)
        delayed = run_prototype(bars, execution_delay=3, evaluation_start=bars[40]['date'])
        self.assertTrue(all(p['quantity'] == 0 for p in delayed['fixed_control']['daily'][:43]))
        self.assertGreater(delayed['fixed_control']['daily'][43]['quantity'], 0)
        self.assertEqual(delayed['risk']['metrics']['mean_exposure'], 0)

    def test_initial_stale_estimate_does_not_delay_fixed_control_start(self):
        bars = copy.deepcopy(self.bars)
        bars[20]['volatility_asof'] = bars[19]['date']
        result = run_prototype(bars)
        self.assertEqual(result['first_signal_index'], 20)
        self.assertEqual(result['first_valid_estimate_index'], 41)
        self.assertEqual(result['fixed_control']['adjustment_fills'][0]['fill_index'], 21)
        self.assertGreaterEqual(result['risk']['adjustment_fills'][0]['fill_index'], 42)
        self.assertEqual(result['by_risk_state']['cash_warmup']['sessions'], 21)

    def test_actual_engine_integration_and_synthetic_findings(self):
        receipt = verify_prototype()
        self.assertTrue(receipt['passed'], receipt['checks'])
        self.assertTrue(receipt['synthetic_only'])
        self.assertEqual(receipt['market_backtest_count'], 0)
        self.assertGreater(receipt['findings']['volatile_rally']['foregone_profit'], 0)
        self.assertGreater(receipt['findings']['sustained_downside']['downside_loss_avoided'], 0)
        self.assertLess(receipt['findings']['sustained_downside']['drawdown_difference_vs_fixed'], 0)
        json.dumps(receipt, allow_nan=False)

    def test_causal_suffix_targets_and_daily_prefix(self):
        original = run_prototype(self.bars)
        changed = copy.deepcopy(self.bars)
        for bar in changed[70:]:
            bar.update(close=bar['open'] * .8, high=bar['open'] * 2, low=bar['open'] * .5, volume=0)
        revised = run_prototype(changed)
        self.assertEqual(original['targets'][:70], revised['targets'][:70])
        self.assertEqual(original['risk']['daily'][:70], revised['risk']['daily'][:70])

    def test_exported_contracts_are_machine_readable_and_not_market_approval(self):
        for contract in (SPEC, A7, A8):
            self.assertIsInstance(contract, dict)
            json.dumps(contract, allow_nan=False)
        self.assertEqual(A8['market_gate']['status'], 'NOT_EVALUATED')
        self.assertEqual(A8['market_gate']['undefined_ratio_or_insufficient_observations'], 'INCONCLUSIVE')
        self.assertEqual(A8['market_gate']['annualized_volatility_ratio_max'], .90)
        self.assertEqual(A8['market_gate']['positive_control_return_retention_min'], .80)

    def test_metrics_report_exposure_and_normalized_return(self):
        result = run_prototype(self.bars)
        for arm in ('risk', 'fixed_control'):
            metrics = result[arm]['metrics']
            self.assertGreater(metrics['mean_exposure'], 0)
            self.assertAlmostEqual(metrics['exposure_normalized_return'], metrics['net_return'] / metrics['mean_exposure'])
            self.assertIsNotNone(metrics['annualized_volatility'])
            self.assertIn('sortino', metrics)

    def test_by_state_uses_delayed_known_state_and_separates_warmup(self):
        bars = _synthetic_bars([.003, -.002] * 35 + [-.08] + [.003, -.002] * 40)
        result = run_prototype(bars, execution_delay=3, evaluation_start=bars[30]['date'])
        groups = result['by_risk_state']
        self.assertEqual(groups['cash_warmup']['sessions'], 33)
        self.assertEqual(groups['shock']['session_dates'][0], bars[73]['date'])
        self.assertNotIn(bars[70]['date'], groups['shock']['session_dates'])
        for group in groups.values():
            self.assertEqual(group['sessions'], len(group['session_dates']))
            for day, source in zip(group['session_dates'], group['signal_indices']):
                index = next(i for i, bar in enumerate(bars) if bar['date'] == day)
                if source is not None:
                    self.assertEqual(source, index - 3)
        self.assertEqual(sum(g['sessions'] for g in groups.values()), len(bars))
        self.assertEqual(groups['cash_warmup']['risk']['sum_daily_returns'], 0)
        self.assertNotIn('recovery_lag_sessions', result['comparison'])
        self.assertEqual(result['comparison']['defensive_state_sessions'], groups['shock']['sessions'] + groups['recovering']['sessions'])

    def test_by_state_return_exposure_cost_and_turnover_reconcile(self):
        bars = _synthetic_bars([.003, -.002] * 35 + [-.08] + [.003, -.002] * 40)
        result = run_prototype(bars)
        for arm in ('risk', 'fixed_control'):
            groups, engine = result['by_risk_state'], result[arm]
            for metric in ('total_cost', 'total_commission', 'total_slippage', 'turnover'):
                self.assertAlmostEqual(sum(g[arm][metric] for g in groups.values()), engine['metrics'][metric])
            compound = math.prod(1 + g[arm]['compounded_return'] for g in groups.values() if g['sessions']) - 1
            self.assertAlmostEqual(compound, engine['metrics']['net_return'])
            self.assertAlmostEqual(sum(g['sessions'] * (g[arm]['mean_exposure'] or 0) for g in groups.values()) / len(bars), engine['metrics']['mean_exposure'])
            for group in groups.values():
                self.assertEqual(len(group[arm]['daily_returns']), group['sessions'])
        self.assertIsNone(result['by_risk_state']['invalid']['risk']['mean_daily_return'])

    def test_recovery_lag_completed_and_right_censored_not_occupancy(self):
        bars = _synthetic_bars([.003, -.002] * 35 + [-.08] + [.003, -.002] * 40)
        result = run_prototype(bars, execution_delay=3)
        recovery = result['recovery_lags']
        self.assertEqual(recovery['completed_count'], 1)
        self.assertEqual(recovery['right_censored_count'], 0)
        episode = recovery['episodes'][0]
        targets = result['targets']
        normal_index = next(i for i, p in enumerate(targets) if i > 70 and p['state'] == 'normal')
        self.assertEqual(episode['sessions'], normal_index - 70)
        self.assertEqual(episode['shock_signal_date'], bars[70]['date'])
        self.assertEqual(episode['shock_execution_date'], bars[73]['date'])
        self.assertEqual(episode['normal_execution_date'], bars[normal_index + 3]['date'])
        short = run_prototype(bars[:77], execution_delay=3)['recovery_lags']
        self.assertEqual(short['completed_count'], 0)
        self.assertEqual(short['right_censored_count'], 1)
        self.assertIsNone(short['mean_completed_sessions'])
        self.assertEqual(short['episodes'][0]['sessions'], 3)
        self.assertTrue(short['episodes'][0]['right_censored'])
        self.assertIsNone(short['episodes'][0]['normal_execution_date'])

    def test_adjustment_ledger_has_known_state_and_target_actual_weights(self):
        bars = _synthetic_bars([.003, -.002] * 35 + [-.08] + [.003, -.002] * 40)
        result = run_prototype(bars, execution_delay=3)
        for arm in ('risk', 'fixed_control'):
            self.assertTrue(result[arm]['adjustment_fills'])
            for fill in result[arm]['adjustment_fills']:
                source, index = fill['signal_index'], fill['fill_index']
                self.assertEqual(fill['risk_state'], result['targets'][source]['state'])
                self.assertEqual(index - source, 3)
                self.assertEqual(fill['target_weight'], result[arm]['daily'][index]['intended_weight'])
                self.assertEqual(fill['actual_weight'], result[arm]['daily'][index]['executed_weight'])
                self.assertEqual(fill['signal_date'], bars[source]['date'])
                self.assertEqual(fill['date'], bars[index]['date'])
                self.assertEqual(fill['reason'], 'risk_target_adjustment')

    def test_state_diagnostics_same_open_no_future_state_leak(self):
        original = run_prototype(self.bars, execution_delay=2)
        changed = copy.deepcopy(self.bars)
        changed[60].update(high=30., low=2., close=20., volume=0.)
        revised = run_prototype(changed, execution_delay=2)
        for state, group in original['by_risk_state'].items():
            self.assertEqual(self.bars[60]['date'] in group['session_dates'], self.bars[60]['date'] in revised['by_risk_state'][state]['session_dates'])
        self.assertIn(self.bars[62]['date'], revised['by_risk_state']['invalid']['session_dates'])

    def test_empty_is_cash_and_invalid_bars_rejected(self):
        self.assertEqual(run_prototype([])['risk']['metrics']['ending_equity'], 100000)
        changed = copy.deepcopy(self.bars)
        changed[20]['close'] = float('nan')
        with self.assertRaises(ValueError):
            run_prototype(changed)


if __name__ == '__main__':
    unittest.main()
