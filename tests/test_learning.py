import contextlib
import copy
import io
import json
import sys
import unittest
from unittest.mock import patch

from marketlab.cli import main
from marketlab.learning import inspect_dataset, synthetic_demo, training_decision


def bars():
    from datetime import date, timedelta
    start = date(2021, 1, 4)
    return [dict(date=(start + timedelta(days=i + 2 * (i // 5))).isoformat(),
                 open=10.0, high=11.0, low=9.0, close=10.0, volume=100.0)
            for i in range(21)]


class LearningTests(unittest.TestCase):
    def test_warmup_and_strict_previous_close_channel(self):
        rows = bars()
        self.assertEqual(training_decision(rows[:20]), 'WARMUP')
        self.assertEqual(training_decision(rows), 'WAIT_EXAMPLE')
        rows[-1].update(open=11.0, close=11.0, low=10.0, high=12.0)
        saved = copy.deepcopy(rows)
        self.assertEqual(training_decision(rows), 'ENTRY_EXAMPLE')
        self.assertEqual(rows, saved)

    def test_exit_uses_prior_lows_not_current_low(self):
        rows = bars()
        rows[-1].update(open=8.0, close=8.0, low=7.0, high=9.0)
        self.assertEqual(training_decision(rows, holding=True), 'EXIT_EXAMPLE')
        self.assertEqual(training_decision(rows), 'WAIT_EXAMPLE')

    def test_high_only_breakout_is_not_close_entry(self):
        rows = bars()
        rows[-1]['high'] = 100.0
        self.assertEqual(training_decision(rows), 'WAIT_EXAMPLE')

    def test_invalid_input_is_rejected(self):
        rows = bars()
        for bad in ([], [*rows, rows[-1]], [dict(rows[0], close=float('nan'))]):
            with self.assertRaises(ValueError):
                training_decision(bad)
        with self.assertRaises(ValueError):
            training_decision(rows, holding='false')

    def test_generated_demo_never_loads_real_data(self):
        with patch('marketlab.learning.load_snapshot') as load:
            result = synthetic_demo()
        load.assert_not_called()
        self.assertEqual(result['entry_example'], 'ENTRY_EXAMPLE')
        self.assertEqual(result['exit_example'], 'EXIT_EXAMPLE')
        self.assertEqual(result['fills_simulated'], 0)
        self.assertFalse(result['performance_computed'])

    def test_real_inspection_never_evaluates_strategy_or_returns_rows(self):
        manifest = dict(provider='baostock', symbol='sh.510500', first_date='2021-01-04',
                        last_date='2021-02-01', bars_sha256='a' * 64, adjustment='none', limitations=[])
        with patch('marketlab.learning.load_snapshot', return_value=(bars(), manifest)) as load, \
                patch('marketlab.learning.training_decision', side_effect=AssertionError('real strategy ran')):
            result = inspect_dataset('snap', consent_path='scoped.json')
        load.assert_called_once_with('snap', consent_path='scoped.json')
        self.assertNotIn('bars', result)
        self.assertNotIn('decision', result)
        self.assertFalse(result['real_strategy_evaluation_performed'])
        self.assertFalse(result['backtest_enabled'])
        with patch('marketlab.learning.load_snapshot', return_value=(bars(), dict(manifest, provider='other'))):
            with self.assertRaises(ValueError):
                inspect_dataset('snap', consent_path='scoped.json')


class LearningCliTests(unittest.TestCase):
    def invoke(self, *args):
        with patch.object(sys, 'argv', ['marketlab', *args]), contextlib.redirect_stdout(io.StringIO()) as output:
            main()
        return json.loads(output.getvalue())

    def test_study_data_forwards_scoped_consent(self):
        with patch('marketlab.learning.inspect_dataset', return_value={'mode': 'LEARNING_ONLY'}) as inspect:
            result = self.invoke('study-data', '--snapshot', 'snap', '--consent', 'scoped.json')
        inspect.assert_called_once_with('snap', consent_path='scoped.json')
        self.assertEqual(result['mode'], 'LEARNING_ONLY')

    def test_cli_demo_is_synthetic(self):
        self.assertEqual(self.invoke('study-demo')['mode'], 'SYNTHETIC_ONLY')

    def test_fetch_baostock_uses_its_explicit_default_not_global_policy(self):
        with patch('marketlab.baostock_source.download', return_value={}) as download:
            self.invoke('fetch', '--source', 'baostock', '--symbol', 'sh.510500', '--output', 'snap')
        from marketlab.baostock_source import DEFAULT_CONSENT_PATH
        self.assertEqual(download.call_args.kwargs['consent_path'], DEFAULT_CONSENT_PATH)
        self.assertEqual(download.call_args.args[:3], ('sh.510500', '2018-01-01', '2025-12-31'))

    def test_fetch_forwards_custom_consent_without_expanding_it(self):
        with patch('marketlab.baostock_source.download', return_value={}) as download:
            self.invoke('fetch', '--source', 'baostock', '--symbol', 'sh.510300', '--start', '2018-01-01',
                        '--end', '2025-12-31', '--output', 'snap', '--consent', 'scoped.json')
        self.assertEqual(download.call_args.kwargs['consent_path'], 'scoped.json')
