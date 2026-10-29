"""All fixtures and events here are generated; no real market inputs are admitted."""
import contextlib
from decimal import Decimal
import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from marketlab.cli import main
from marketlab.learning import synthetic_settlement_demo


class SettlementLearningTests(unittest.TestCase):
    def test_generated_chain_replay_and_each_cash_reservation_identity(self):
        result = synthetic_settlement_demo()
        self.assertEqual(result['mode'], 'SYNTHETIC_ONLY')
        for key in ('real_data_loaded', 'performance_computed', 'training_decision_called'):
            self.assertFalse(result[key])
        for key in ('checkpoint_restored_equal', 'full_replay_equal', 'duplicate_event_noop'):
            self.assertTrue(result[key])
        self.assertEqual(result['network_calls'], 0)
        self.assertEqual(result['failed_events_atomic'],
                         ['cash-already-promised', 'receivable-is-not-cash', 'payment-too-early'])
        for step in result['trace']:
            self.assertEqual(Decimal(step['cash']), Decimal(step['reserved']) + Decimal(step['available']))
            self.assertGreaterEqual(Decimal(step['available']), 0)
            self.assertGreaterEqual(step['units_reserved'], 0)
            self.assertLessEqual(step['units_reserved'], step['units'])
        state = result['final']
        self.assertEqual(state['cash'], '100')
        self.assertEqual(state['units'], 0)
        self.assertEqual(Decimal(state['receivables']), 0)
        self.assertEqual(Decimal(state['cash_reserved']), 0)
        self.assertEqual(state['units_reserved'], 0)
        dividend = state['dividends']['cash-right']
        self.assertEqual(dividend['registered_units'], 6)
        self.assertEqual(dividend['status'], 'paid')
        recognition = next(x for x in state['journal'] if x['kind'] == 'dividend_recognition')
        payment = next(x for x in state['journal'] if x['kind'] == 'dividend_payment')
        self.assertEqual(Decimal(recognition['cash_delta']), 0)
        self.assertEqual(Decimal(recognition['receivables_delta']), 6)
        self.assertEqual(Decimal(payment['cash_delta']), 6)
        self.assertEqual(Decimal(payment['receivables_delta']), -6)
        self.assertEqual(payment['session'], 7)
        cash, receivables, units = Decimal('100'), Decimal('0'), 0
        for entry in state['journal']:
            cash += Decimal(entry['cash_delta'])
            receivables += Decimal(entry['receivables_delta'])
            units += entry['units_delta']
            self.assertEqual(cash, Decimal(entry['cash_balance']))
            self.assertEqual(receivables, Decimal(entry['receivables_balance']))
            self.assertEqual(units, entry['units_balance'])
        self.assertEqual((cash, receivables, units), (Decimal('100'), Decimal('0'), 0))

    def test_generated_demo_runs_with_file_data_strategy_and_network_disabled(self):
        forbidden = AssertionError('real IO or strategy entered settlement demo')
        with patch('marketlab.learning.load_snapshot', side_effect=forbidden), \
                patch('marketlab.data.load_snapshot', side_effect=forbidden), \
                patch('marketlab.learning.training_decision', side_effect=forbidden), \
                patch('socket.socket', side_effect=forbidden), \
                patch.object(Path, 'open', side_effect=forbidden), \
                patch('builtins.open', side_effect=forbidden):
            self.assertTrue(synthetic_settlement_demo()['full_replay_equal'])

    def test_cli_runs_generated_only_and_rejects_external_input_flags(self):
        with patch.object(sys, 'argv', ['marketlab', 'study-settlement-demo']), \
                contextlib.redirect_stdout(io.StringIO()) as output:
            main()
        self.assertEqual(json.loads(output.getvalue())['final']['cash'], '100')
        for flag in ('--snapshot', '--input', '--restore'):
            with self.subTest(flag=flag), \
                    patch.object(sys, 'argv', ['marketlab', 'study-settlement-demo', flag, 'never-opened']), \
                    contextlib.redirect_stderr(io.StringIO()), \
                    patch('marketlab.learning.synthetic_settlement_demo') as demo:
                with self.assertRaises(SystemExit) as caught:
                    main()
                self.assertNotEqual(caught.exception.code, 0)
                demo.assert_not_called()


if __name__ == '__main__':
    unittest.main()
