"""Predeclared synthetic gap, delay and terminal-order counterexamples; no ranking."""
import unittest
from decimal import Decimal as D

from marketlab.learning import training_decision
from marketlab.research_spec import _generated_bars
from marketlab.synthetic_account import (SyntheticAccount, SyntheticDecision,
                                         SyntheticFees, SyntheticFill, SyntheticRules)


FEES = SyntheticFees(D(0), D(0), D(0))


def candidate():
    return SyntheticAccount(symbol='SYNTH.SCENARIO', initial_cash=D(100),
                            rules=SyntheticRules(1, 1, True))


def entry(account, bars):
    assert training_decision(bars[:21]) == 'ENTRY_EXAMPLE'
    account.create_order(SyntheticDecision('buy-20', 20, 'buy', 1))
    account.accept_order('buy-20', 20, cash_limit=D(20))


class SyntheticScenarioTests(unittest.TestCase):
    def test_gap_above_reserved_total_cost_is_atomic_then_cancel_releases_budget(self):
        bars = _generated_bars()
        bars[21].update(open=21.0, high=22.0)
        account = candidate()
        entry(account, bars)
        before = account.snapshot()
        self.assertEqual(before['cash_reserved'], D(20))
        gap = SyntheticFill('gap-fill', 'buy-20', 21, 1, D(str(bars[21]['open'])), FEES)
        with self.assertRaisesRegex(ValueError, 'cash_limit budget'):
            account.fill(gap)
        self.assertEqual(account.snapshot(), before)
        account.cancel_order('buy-20', 21)
        after = account.snapshot()
        self.assertEqual((after['cash_reserved'], after['available_cash'], after['units']),
                         (D(0), D(100), 0))
        with self.assertRaises(ValueError):
            account.fill(gap)
        self.assertEqual(account.snapshot(), after)

    def test_delay_suppresses_duplicate_entry_and_fills_at_later_open(self):
        bars = _generated_bars()
        bars[21]['close'] = 12.0
        account = candidate()
        entry(account, bars)
        self.assertEqual(training_decision(bars[:22], holding=False), 'ENTRY_EXAMPLE')
        before = account.snapshot()
        self.assertEqual(training_decision(bars[:22], holding=False, pending=True), 'PENDING_EXAMPLE')
        with self.assertRaises(ValueError):
            training_decision(bars[:22], pending=1)
        self.assertEqual(account.snapshot(), before)
        self.assertEqual(list(before['orders']), ['buy-20'])
        self.assertEqual(before['units'], 0)
        fill = SyntheticFill('delayed-fill', 'buy-20', 22, 1, D(str(bars[22]['open'])), FEES)
        account.fill(fill)
        after = account.snapshot()
        self.assertEqual((after['cash'], after['units'], after['session']), (D(90), 1, 22))
        self.assertEqual([event['session'] for event in after['events']], [20, 20, 22])
        self.assertEqual(after['journal'][0]['reference_unit_price'], D(str(bars[22]['open'])))

    def test_reject_and_cancel_leave_no_fill_or_reserved_assets(self):
        bars = _generated_bars()
        self.assertEqual(training_decision(bars[:21]), 'ENTRY_EXAMPLE')
        rejected = candidate()
        rejected.create_order(SyntheticDecision('no', 20, 'buy', 1))
        rejected.reject_order('no', 20, 'invented veto')
        rejected_before = rejected.snapshot()
        with self.assertRaises(ValueError):
            rejected.fill(SyntheticFill('no-fill', 'no', 21, 1, D(12), FEES))
        self.assertEqual(rejected.snapshot(), rejected_before)
        account = candidate()
        entry(account, bars)
        account.cancel_order('buy-20', 20)
        cancelled_before = account.snapshot()
        with self.assertRaises(ValueError):
            account.fill(SyntheticFill('late-fill', 'buy-20', 21, 1, D(12), FEES))
        self.assertEqual(account.snapshot(), cancelled_before)
        for state in (rejected_before, cancelled_before):
            self.assertEqual((state['cash'], state['units'], state['cash_reserved'],
                              state['available_cash'], state['units_reserved']),
                             (D(100), 0, D(0), D(100), 0))
            self.assertEqual(state['journal'], [])


if __name__ == '__main__':
    unittest.main()
