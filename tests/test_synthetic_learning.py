"""Integration checks use only invented values, with market and file IO denied."""
import ast
import contextlib
from decimal import Decimal
from datetime import date, timedelta
import io
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from marketlab.cli import main
from marketlab.learning import inspect_dataset, synthetic_account_demo, training_decision
from marketlab.synthetic_account import (SyntheticAccount, SyntheticAction, SyntheticDecision, SyntheticFees,
                                         SyntheticFill, SyntheticRules)


class SyntheticLearningIntegrationTests(unittest.TestCase):
    def test_complete_chain_reconciles_every_cash_and_unit_change(self):
        result = synthetic_account_demo()
        self.assertEqual(result['mode'], 'SYNTHETIC_ONLY')
        self.assertTrue(result['strategy_agnostic'])
        self.assertFalse(result['training_decision_called'])
        self.assertFalse(result['real_data_loaded'])
        self.assertFalse(result['performance_computed'])
        self.assertEqual(result['network_calls'], 0)
        self.assertTrue(result['fill_replay_unchanged'])
        state = result['final']
        cash, units = Decimal('1000'), 0
        for entry in state['journal']:
            cash += Decimal(entry['cash_delta'])
            units += entry['units_delta']
            self.assertEqual(cash, Decimal(entry['cash_balance']))
            self.assertEqual(units, entry['units_balance'])
        self.assertEqual(cash, Decimal('997.0705'))
        self.assertEqual(cash, Decimal(state['cash']))
        self.assertEqual(units, state['units'])
        self.assertEqual(units, 0)
        self.assertEqual(len(state['fills']), 3)
        self.assertEqual(state['orders']['cancel-example']['filled_units'], 0)
        self.assertEqual(state['orders']['cancel-example']['status'], 'cancelled')
        self.assertEqual(state['orders']['reject-example']['status'], 'rejected')
        for item in result['corporate_action_conservation']:
            self.assertEqual(Decimal(item['economic_value_before']), Decimal(item['economic_value_after']))
        self.assertEqual([a['kind'] for a in result['corporate_action_conservation']],
                         ['cash_distribution', 'share_conversion', 'share_split'])
        self.assertEqual([a['units_after'] for a in result['corporate_action_conservation']], [10, 7, 11])
        self.assertEqual([Decimal(a['cash_delta']) for a in result['corporate_action_conservation']],
                         [Decimal('10'), Decimal('6'), Decimal('-4')])

    def test_demo_does_not_read_paths_market_data_strategy_or_network(self):
        forbidden = AssertionError('IO or strategy entered synthetic account demo')
        with patch('marketlab.learning.load_snapshot', side_effect=forbidden), \
                patch('marketlab.data.load_snapshot', side_effect=forbidden), \
                patch('marketlab.learning.training_decision', side_effect=forbidden), \
                patch('socket.socket', side_effect=forbidden), \
                patch.object(Path, 'open', side_effect=forbidden), \
                patch('builtins.open', side_effect=forbidden):
            self.assertEqual(synthetic_account_demo()['final']['units'], 0)

    def test_cli_only_has_a_generated_demo_not_a_real_input_route(self):
        with patch.object(sys, 'argv', ['marketlab', 'study-account-demo']), \
                contextlib.redirect_stdout(io.StringIO()) as output:
            main()
        self.assertEqual(json.loads(output.getvalue())['final']['cash'], '997.0705')
        with patch.object(sys, 'argv', ['marketlab', 'study-account-demo', '--snapshot', 'not-opened']), \
                contextlib.redirect_stderr(io.StringIO()), \
                patch('marketlab.learning.synthetic_account_demo') as demo:
            with self.assertRaises(SystemExit) as caught:
                main()
        self.assertNotEqual(caught.exception.code, 0)
        demo.assert_not_called()

    def test_decisions_are_not_bound_to_the_channel_teaching_strategy(self):
        zero = Decimal('0')
        account = SyntheticAccount(symbol='SYNTH.OTHER', initial_cash=Decimal('100'),
                                   rules=SyntheticRules(1, 0, True))
        decision = SyntheticDecision('unrelated-policy', 7, 'buy', 3)
        with patch('marketlab.learning.training_decision', side_effect=AssertionError('strategy coupling')):
            account.create_order(decision)
            account.accept_order(decision.order_id, 7, cash_limit=Decimal('10'))
            account.fill(SyntheticFill('f', decision.order_id, 8, 3, Decimal('2'),
                                       SyntheticFees(zero, zero, zero)))
        self.assertEqual(account.snapshot()['cash'], Decimal('94'))
        self.assertEqual(account.snapshot()['units'], 3)

    def test_teaching_signal_from_generated_bars_cannot_fill_on_signal_bar(self):
        history = [dict(date=(date(2030, 1, 1) + timedelta(days=step)).isoformat(),
                        open=10, high=13, low=9, close=10, volume=100) for step in range(21)]
        history[-1]['close'] = 12
        self.assertEqual(training_decision(history), 'ENTRY_EXAMPLE')
        account = SyntheticAccount(symbol='SYNTH.BRIDGE', initial_cash=Decimal('100'),
                                   rules=SyntheticRules(1, 0, True))
        account.create_order(SyntheticDecision('example-only', 20, 'buy', 1))
        account.accept_order('example-only', 20, cash_limit=Decimal('20'))
        zero = Decimal('0')
        fees = SyntheticFees(zero, zero, zero)
        before = account.snapshot()
        with self.assertRaises(ValueError):
            account.fill(SyntheticFill('same-bar', 'example-only', 20, 1, Decimal('12'), fees))
        self.assertEqual(account.snapshot(), before)
        account.fill(SyntheticFill('next-bar', 'example-only', 21, 1, Decimal('13'), fees))
        self.assertEqual(account.snapshot()['units'], 1)

    def test_existing_data_inspection_still_denies_pending_before_reading_rows(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            consent = root / 'pending.json'
            consent.write_text(json.dumps({'schema_version': 1, 'status': 'pending'}))
            with self.assertRaisesRegex(ValueError, 'data access consent is not granted'):
                inspect_dataset(root / 'nonexistent-synthetic-snapshot', consent_path=consent)
            self.assertFalse((root / 'nonexistent-synthetic-snapshot').exists())

    def test_real_symbols_and_untyped_market_rows_are_rejected(self):
        rules = SyntheticRules(1, 0, True)
        for symbol in ('sh.510500', 'sh.510300', 'sh510500', 'SYNTH.510500'):
            with self.assertRaises(ValueError):
                SyntheticAccount(symbol=symbol, initial_cash=Decimal('10'), rules=rules)
        account = SyntheticAccount(symbol='SYNTH.TEST', initial_cash=Decimal('10'), rules=rules)
        before = account.snapshot()
        for value in ('not-a-data-path', {'date': '2000-01-01', 'close': '1'}):
            with self.assertRaises(ValueError):
                account.create_order(value)
        self.assertEqual(account.snapshot(), before)

    def test_floor_and_ceil_multi_lot_actions_never_unlock_late_units(self):
        zero = Decimal('0')
        fees = SyntheticFees(zero, zero, zero)
        for rounding, expected_units, expected_cash in [('floor', 4, '96'), ('ceil', 5, '92')]:
            with self.subTest(rounding=rounding):
                account = SyntheticAccount(symbol='SYNTH.LOCK', initial_cash=Decimal('100'),
                                           rules=SyntheticRules(1, 3, True))
                for step in (1, 2):
                    identity = f'buy-{step}'
                    account.create_order(SyntheticDecision(identity, step - 1, 'buy', 3))
                    account.accept_order(identity, step - 1, cash_limit=Decimal('5'))
                    account.fill(SyntheticFill(identity, identity, step, 3, Decimal('1'), fees))
                account.apply_action(SyntheticAction('convert', 2, 'share_conversion',
                                     Decimal('3'), Decimal('4'), rounding, ratio=Decimal('.75')))
                self.assertEqual(account.snapshot()['units'], expected_units)
                self.assertEqual(account.snapshot()['cash'], Decimal(expected_cash))
                account.create_order(SyntheticDecision('sell-all', 2, 'sell', expected_units))
                before = account.snapshot()
                with self.assertRaises(ValueError):
                    account.accept_order('sell-all', 4)
                self.assertEqual(account.snapshot(), before)
                account.create_order(SyntheticDecision('sell-early', 2, 'sell', 2))
                account.accept_order('sell-early', 4)
                account.fill(SyntheticFill('allowed', 'sell-early', 4, 2, Decimal('4'), fees))
                account.cancel_order('sell-all', 4)
                account.create_order(SyntheticDecision('sell-late', 4, 'sell', expected_units - 2))
                account.accept_order('sell-late', 5)
                account.fill(SyntheticFill('remaining', 'sell-late', 5, expected_units - 2, Decimal('4'), fees))
                self.assertEqual(account.snapshot()['units'], 0)

    def test_account_dependency_graph_excludes_real_data_and_strategy_modules(self):
        # Code inspection only; no data files or market values are read.
        source = Path(__file__).resolve().parents[1] / 'marketlab/synthetic_account.py'
        tree = ast.parse(source.read_text())
        imports = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imports.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                imports.append(node.module or '')
        self.assertTrue(set(imports) <= {'copy', 'dataclasses', 'decimal', 're'})


if __name__ == '__main__':
    unittest.main()
