"""The causal fixture admits only generated bars and uses no market or file IO."""
import contextlib
from decimal import Decimal
import io
import json
from pathlib import Path
import socket
import sys
import unittest
from unittest.mock import patch

from marketlab.cli import main
from marketlab.learning import synthetic_causal_fixture


class SyntheticCausalFixtureTests(unittest.TestCase):
    def test_fixed_candidate_fills_only_on_later_opens_and_baseline_is_unchanged(self):
        result = synthetic_causal_fixture()
        self.assertEqual(result['mode'], 'SYNTHETIC_ONLY')
        self.assertFalse(result['real_data_loaded'])
        self.assertFalse(result['performance_computed'])
        self.assertFalse(result['parameter_search_performed'])
        self.assertEqual(result['network_calls'], 0)
        self.assertEqual([(x['session'], x['decision']) for x in result['candidate']['decisions']],
                         [(20, 'ENTRY_EXAMPLE'), (22, 'EXIT_EXAMPLE')])
        self.assertEqual([(x['session'], x['side'], x['reference_open']) for x in result['candidate']['fills']],
                         [(21, 'buy', '12.0'), (23, 'sell', '7.0')])
        final = result['candidate']['final']
        self.assertEqual(final['units'], 0)
        self.assertEqual(final['cash'], '95.0')
        baseline = result['no_trade_baseline']
        self.assertEqual(baseline['decisions'], [])
        self.assertEqual(baseline['fills'], [])
        self.assertEqual(baseline['final']['cash'], '100')
        self.assertEqual(baseline['final']['units'], 0)
        self.assertEqual((baseline['final']['session'], result['candidate']['final']['session']), (-1, 23))
        self.assertEqual(baseline['clock_scope'], 'untouched_initial_state_not_session_23')
        cash, units = Decimal('100'), 0
        for entry in final['journal']:
            cash += Decimal(entry['cash_delta'])
            units += entry['units_delta']
            self.assertEqual(cash, Decimal(entry['cash_balance']))
            self.assertEqual(units, entry['units_balance'])
        self.assertEqual((cash, units), (Decimal('95.0'), 0))

    def test_fixture_and_cli_do_not_open_files_or_network(self):
        forbidden = AssertionError('causal fixture attempted external IO')
        with patch.object(Path, 'open', side_effect=forbidden), \
                patch('builtins.open', side_effect=forbidden), \
                patch.object(socket, 'socket', side_effect=forbidden):
            self.assertEqual(synthetic_causal_fixture()['candidate']['final']['units'], 0)
        with patch.object(sys, 'argv', ['marketlab', 'study-causal-demo']), \
                contextlib.redirect_stdout(io.StringIO()) as output:
            main()
        self.assertEqual(json.loads(output.getvalue())['mode'], 'SYNTHETIC_ONLY')
        with patch.object(sys, 'argv', ['marketlab', 'study-causal-demo', '--snapshot', 'never-opened']), \
                contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                main()


if __name__ == '__main__':
    unittest.main()
