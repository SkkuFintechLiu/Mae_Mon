import copy
import unittest
from itertools import product

from marketlab.research_critic import CHECKS, evaluate_research


class CriticTests(unittest.TestCase):
    def setUp(self):
        self.plan = {'strategy_family': 'breakout', 'strategy': 'prior close breakout; next-open',
                     'network_collection': False, 'parameters_frozen_before_performance_evaluation': True,
                     'baseline_parameters': {'entry_lookback': 20, 'exit_lookback': 10, 'max_holding_days': 20},
                     'parameter_grid': {'entry_lookback': [20, 40], 'exit_lookback': [10, 20],
                                        'max_holding_days': [20, 40]},
                     'validation': ['2023-01-01', '2023-12-31'],
                     'test': ['2024-01-01', '2025-12-31']}
        self.result = {'baseline': self.plan['baseline_parameters'].copy(),
                       'selected': self.plan['baseline_parameters'].copy(),
                       'candidates': [{'config': dict(zip(self.plan['parameter_grid'], values)),
                                       'validation': {'pooled': {'sharpe': 1. if values == (20, 10, 20) else 0.,
                                                                 'max_drawdown': .1}}}
                                      for values in product(*self.plan['parameter_grid'].values())],
                       'return_basis': 'price_only', 'improvement_criteria_passed': True,
                       'failure_reasons': [],
                       'selected_test': {'sh.510300': {
                           'price_return': .01, 'round_trips': 3, 'total_commission': 10.,
                           'total_slippage': 5., 'total_cost': 15.,
                           'turnover_ratio_gross_notional_over_mean_equity': 2.},
                           'sh.510500': {'status': 'excluded_due_unresolved_adjustment'}}}
        self.provenance = {'engine_sha256': 'b' * 64,
                           'inputs': {s: {'raw_sha256': 'a' * 64,
                                          'test_status': 'excluded_due_unresolved_adjustment' if s.endswith('500') else 'eligible'}
                                      for s in ('sh.510300', 'sh.510500')}}
        self.permissions = {'status': 'granted', 'derived_historical_use': True,
                            'permitted_purposes': ['local_historical_research', 'derived_historical_use'],
                            'live_trading': False}

    def review(self):
        return evaluate_research(self.plan, self.result, self.provenance, self.permissions)

    def test_read_only_seven_checks_family_risk_and_limited_claims(self):
        before = copy.deepcopy((self.plan, self.result, self.provenance, self.permissions))
        report = self.review()
        self.assertEqual(set(report['checks']), set(CHECKS))
        self.assertEqual(report['status'], 'review_only')
        self.assertEqual(report['checks']['search']['verdict'], 'pass')
        self.assertEqual(report['checks']['oos']['verdict'], 'caution')
        self.assertIn('False breakouts', report['a7_risk']['risk_flags'][0])
        self.assertEqual((self.plan, self.result, self.provenance, self.permissions), before)
        self.assertNotIn('Authorized paper/live trading', report['allowed_claims'])

    def test_reject_unsupported_profit_and_bad_source_or_permission(self):
        self.result['claim'] = 'Guaranteed profitable and live ready'
        self.provenance['inputs']['sh.510300']['raw_sha256'] = 'not-a-hash'
        self.permissions['status'] = 'pending'
        report = self.review()
        self.assertEqual(report['status'], 'reject')
        self.assertEqual(report['checks']['data_quality']['verdict'], 'fail')
        self.assertEqual(report['checks']['evidence_alignment']['verdict'], 'fail')
        self.assertEqual(report['allowed_claims'], [])

    def test_reject_duplicate_grid_or_non_validation_selection(self):
        second = copy.deepcopy(self.result['candidates'][1])
        self.result['candidates'][1] = copy.deepcopy(self.result['candidates'][0])
        self.assertEqual(self.review()['checks']['search']['verdict'], 'fail')
        self.result['candidates'][1] = second
        self.result['selected'] = second['config']
        self.assertEqual(self.review()['checks']['search']['verdict'], 'fail')

    def test_reject_test_reuse_or_search_drift_or_failed_thresholds(self):
        self.result['test_used_for_selection'] = True
        self.result['failure_reasons'] = ['test drawdown worse']
        self.result['improvement_criteria_passed'] = False
        review = evaluate_research(self.plan, self.result, self.provenance, self.permissions,
                                   history=[{'test_used_for_revision': True}])
        self.assertEqual(review['checks']['search']['verdict'], 'fail')
        self.assertEqual(review['checks']['oos']['verdict'], 'fail')
        self.assertEqual(review['checks']['failure_conditions']['verdict'], 'fail')

    def test_baseline_only_and_family_risks(self):
        self.result.pop('selected')
        self.result.pop('candidates')
        self.result.pop('selected_test')
        self.result['test'] = {'sh.510300': self.result.get('baseline_test', {'total_commission': 0.,
            'total_slippage': 0., 'total_cost': 0., 'turnover_ratio_gross_notional_over_mean_equity': 0.}),
            'sh.510500': {'status': 'excluded_due_unresolved_adjustment'}}
        for family, word in [('trend_following', 'Whipsaw'), ('mean_reversion', 'Falling-knife')]:
            self.plan['strategy_family'] = family
            review = self.review()
            self.assertEqual(review['checks']['search']['verdict'], 'pass')
            self.assertIn(word, review['a7_risk']['risk_flags'][0])
            self.assertEqual(review['checks']['failure_conditions']['verdict'], 'caution')

    def test_reject_non_dict_input(self):
        with self.assertRaises(ValueError):
            evaluate_research({}, None, {}, {})


class DiagnosticCriticTests(unittest.TestCase):
    def setUp(self):
        symbols = ('sh.510300', 'sh.510500')
        hashes = {symbol: 'a' * 64 for symbol in symbols}
        self.plan = {'schema_version': 2, 'kind': 'volatility_regime_diagnostic',
                     'strategy_family': 'breakout', 'parameter_search': False,
                     'data_availability': {'raw_sha256': hashes}, 'permission': {'allowed': True},
                     'windows': {'threshold_estimation': ['2018-01-01', '2021-12-31'],
                                 'diagnostic': ['2023-01-01', '2023-12-31'],
                                 'revealed_test_forbidden': ['2024-01-01', '2025-12-31']},
                     'variables': {'entry_signal': 'close > previous 20 closes',
                                   'volatility': 'prior ten closes; exclude event close'},
                     'commission_slippage_claim': 'No fills or trading P&L evaluated',
                     'dividend_policy': 'Raw close observations exclude cash distributions',
                     'resource_budget': {'max_input_bars': 3000, 'max_trials': 1}}
        self.raw = {'result': {symbol: {'high_count': 4, 'low_count': 3,
                                       'high_minus_low': -.01} for symbol in symbols},
                    'evaluation': {'sufficient_group_observations': True,
                                   'fixed_hypothesis_supported_descriptively': True,
                                   'status': 'descriptive_support_only',
                                   'independent_oos_evidence': False},
                    'resource_use': {'input_bars': 2400, 'trials': 1},
                    'data_fingerprints': hashes.copy(),
                    'code_fingerprints': {'research_experiments_v2.py': 'b' * 64}}
        self.provenance = {'inputs': {symbol: {'raw_sha256': digest} for symbol, digest in hashes.items()}}
        self.permissions = {'status': 'granted', 'derived_historical_use': True,
                            'permitted_purposes': ['derived_historical_use'], 'live_trading': False}

    def review(self):
        return evaluate_research(self.plan, self.raw, self.provenance, self.permissions)

    def test_support_is_descriptive_never_oos_or_pnl(self):
        before = copy.deepcopy((self.plan, self.raw, self.provenance, self.permissions))
        result = self.review()
        self.assertEqual(result['status'], 'review_only')
        self.assertEqual(set(result['checks']), set(CHECKS))
        self.assertEqual(result['checks']['search']['verdict'], 'pass')
        self.assertEqual(result['checks']['failure_conditions']['verdict'], 'caution')
        self.assertIn('Independent OOS efficacy', result['prohibited_claims'])
        self.assertEqual((self.plan, self.raw, self.provenance, self.permissions), before)

    def test_before_execution_preflight_is_caution_not_old_grid_rejection(self):
        self.raw = {}
        report = self.review()
        self.assertEqual(report['status'], 'review_only')
        self.assertEqual(report['checks']['search']['verdict'], 'pass')
        self.assertEqual(report['checks']['failure_conditions']['verdict'], 'caution')

    def test_reject_revealed_test_budget_lookahead_and_false_evaluation(self):
        self.plan['windows']['diagnostic'] = ['2024-01-01', '2024-12-31']
        self.plan['variables']['volatility'] = 'future close'
        self.raw['resource_use']['trials'] = 2
        self.raw['evaluation']['independent_oos_evidence'] = True
        report = self.review()
        self.assertEqual(report['status'], 'reject')
        self.assertEqual(report['checks']['oos']['verdict'], 'fail')
        self.assertEqual(report['checks']['lookahead']['verdict'], 'fail')
        self.assertEqual(report['checks']['search']['verdict'], 'fail')
        self.raw['evaluation']['fixed_hypothesis_supported_descriptively'] = False
        self.assertEqual(self.review()['checks']['failure_conditions']['verdict'], 'fail')

    def test_reject_mismatched_input_hash_or_overclaim(self):
        self.raw['data_fingerprints']['sh.510500'] = 'b' * 64
        self.raw['claim'] = 'Guaranteed profitable strategy'
        self.assertEqual(self.review()['checks']['evidence_alignment']['verdict'], 'fail')
