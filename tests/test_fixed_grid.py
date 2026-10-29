import json
import math
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

from marketlab.fixed_grid import GRID, WINDOWS, _sharpe, evaluate_baseline, evaluate_fixed_grid


class FixedGridTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(__file__).resolve().parents[1] / 'config'
        cls.authorization = json.loads((root / 'research_authorization.baostock_etf_research.json').read_text())
        cls.consent = json.loads((root / 'data_access_consent.baostock_etf_research.json').read_text())

    def bars(self):
        day = date(2018, 1, 1)
        output = {'sh.510300': [], 'sh.510500': []}
        while day <= date(2025, 12, 31):
            if day.weekday() < 5:
                for j, symbol in enumerate(output):
                    i = len(output[symbol])
                    close = 3 + j + i * .0005 + .12 * math.sin(i / 17 + j)
                    output[symbol].append({'date': day.isoformat(), 'open': close,
                                           'high': close + .2, 'low': close - .2,
                                           'close': close, 'volume': 100000})
            day += timedelta(days=1)
        return output

    def test_frozen_search_and_test_once_after_selection(self):
        bars = self.bars()
        with patch('marketlab.fixed_grid.run_backtest', wraps=__import__('marketlab.fixed_grid', fromlist=['run_backtest']).run_backtest) as runner:
            result = evaluate_fixed_grid(bars, authorization=self.authorization, consent=self.consent)
        self.assertEqual(len(GRID), 8)
        self.assertEqual(len(result['candidates']), 8)
        self.assertEqual(result['windows'], WINDOWS)
        self.assertEqual(result['baseline_test']['sh.510500']['status'],
                         'excluded_due_unresolved_adjustment')
        self.assertIn(result['selected'], GRID)
        self.assertEqual(runner.call_count, 33 if result['selected'] == GRID[0] else 34)
        json.dumps(result, allow_nan=False)
        self.assertIn('turnover_ratio_gross_notional_over_mean_equity',
                      result['baseline_test']['sh.510300'])
        self.assertIn('total_cost', result['baseline_test']['sh.510300'])
        self.assertTrue(all(not any(row['date'].startswith('2022') for row in call.args[0])
                            for call in runner.call_args_list))
        self.assertTrue(all(call.args[0][0]['date'][:4] != '2024' for call in runner.call_args_list[:32]))
        self.assertTrue(all(call.args[0][0]['date'][:4] == '2024' for call in runner.call_args_list[32:]))

    def test_baseline_only_never_searches_or_tests_510500(self):
        bars = self.bars()
        bars['sh.510500'] = [row for row in bars['sh.510500'] if row['date'] < '2024']
        with patch('marketlab.fixed_grid.run_backtest', wraps=__import__('marketlab.fixed_grid', fromlist=['run_backtest']).run_backtest) as runner:
            result = evaluate_baseline(bars, authorization=self.authorization, consent=self.consent)
        self.assertEqual(runner.call_count, 5)
        self.assertNotIn('candidates', result)
        self.assertEqual(result['test']['sh.510500']['status'], 'excluded_due_unresolved_adjustment')
        json.dumps(result, allow_nan=False)

    def test_zero_variance_sharpe_undefined_not_infinite(self):
        self.assertIsNone(_sharpe([100, 100, 100]))
        self.assertIsNone(_sharpe([100, 101, 102.01]))

    def test_reject_changed_grid_and_missing_consent(self):
        bars = self.bars()
        grant = {**self.authorization, 'parameter_grid': {'entry_lookback': [20]}}
        with self.assertRaisesRegex(ValueError, 'preregistered'):
            evaluate_fixed_grid(bars, authorization=grant, consent=self.consent)
        with self.assertRaisesRegex(ValueError, 'consent'):
            evaluate_fixed_grid(bars, authorization=self.authorization,
                                consent={**self.consent, 'status': 'pending'})

    def test_reject_short_or_mismatched_windows(self):
        bars = self.bars()
        bars['sh.510500'] = [row for row in bars['sh.510500'] if not row['date'].startswith('2023')]
        with self.assertRaisesRegex(ValueError, 'fewer than 43'):
            evaluate_fixed_grid(bars, authorization=self.authorization, consent=self.consent)
        bars = self.bars()
        bars['sh.510500'] = [row for row in bars['sh.510500'] if row['date'] != '2023-03-01']
        with self.assertRaisesRegex(ValueError, 'trading dates differ'):
            evaluate_fixed_grid(bars, authorization=self.authorization, consent=self.consent)
