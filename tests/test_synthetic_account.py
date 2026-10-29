import unittest
from dataclasses import FrozenInstanceError, replace
from decimal import Decimal as D, localcontext

from marketlab.synthetic_account import (
    SyntheticAccount, SyntheticAction, SyntheticDecision, SyntheticFees,
    SyntheticFill, SyntheticRules,
)


ZERO_FEES = SyntheticFees(D('0'), D('0'), D('0'))


def account(cash='1000', lot_size=1, delay=0, odd=True):
    return SyntheticAccount(symbol='SYNTH.UNIT', initial_cash=D(cash),
                            rules=SyntheticRules(lot_size, delay, odd))


def order(a, name, session, side, units):
    a.create_order(SyntheticDecision(name, session, side, units))
    return a.accept_order(name, session, cash_limit=a.snapshot()['available_cash'] if side == 'buy' else None)


def buy(a, units=10, price='10', session=1, name='buy'):
    order(a, name, session - 1, 'buy', units)
    return a.fill(SyntheticFill(name + '-fill', name, session, units, D(price), ZERO_FEES))


class SyntheticAccountTests(unittest.TestCase):
    def assert_identity(self, a):
        state = a.snapshot()
        cash, units = state['initial_cash'], 0
        for record in state['journal']:
            cash += record['cash_delta']
            units += record['units_delta']
            self.assertEqual((cash, units), (record['cash_balance'], record['units_balance']))
            self.assertGreaterEqual(cash, 0)
            self.assertGreaterEqual(units, 0)
            if record['kind'] != 'fill':
                self.assertEqual(record['synthetic_value_before'], record['synthetic_value_after'])
        self.assertEqual((cash, units), (state['cash'], state['units']))
        self.assertEqual(units, sum(lot['units'] for lot in state['lots']))

    def assert_atomic(self, a, call):
        before = a.snapshot()
        with self.assertRaises(ValueError):
            call()
        self.assertEqual(before, a.snapshot())
        self.assert_identity(a)

    def test_full_generated_chain_and_independent_reconciliation(self):
        a = account()
        order(a, 'first', 0, 'buy', 10)
        self.assertEqual(a.snapshot()['orders']['first']['status'], 'accepted')
        f1 = SyntheticFill('part', 'first', 1, 4, D('10'), SyntheticFees(D('.01'), D('1'), D('.1')))
        partial = a.fill(f1)
        self.assertEqual((partial['status'], partial['remaining_units']), ('partially_filled', 6))
        self.assertEqual(a.snapshot()['cash'], D('958.6'))
        a.fill(SyntheticFill('rest', 'first', 2, 6, D('10'), ZERO_FEES))
        self.assertEqual(a.snapshot()['orders']['first']['status'], 'filled')
        self.assert_identity(a)
        distribution = SyntheticAction('cash', 2, 'cash_distribution', D('10'), D('9'), 'exact', cash_per_unit=D('1'))
        record = a.apply_action(distribution)
        self.assertEqual(record['cash_delta'], D('10'))
        conversion = SyntheticAction('conversion', 3, 'share_conversion', D('9'), D('15'), 'floor', ratio=D('.6'))
        a.apply_action(conversion)
        split = SyntheticAction('split', 4, 'share_split', D('15'), D('5'), 'exact', ratio=D('3'))
        a.apply_action(split)
        self.assertEqual(a.snapshot()['units'], 18)
        order(a, 'sell', 4, 'sell', 18)
        a.fill(SyntheticFill('sell-part', 'sell', 5, 8, D('5'), ZERO_FEES))
        a.fill(SyntheticFill('sell-rest', 'sell', 6, 10, D('5'), ZERO_FEES))
        self.assertEqual(a.snapshot()['units'], 0)
        self.assertEqual(a.snapshot()['cash'], D('998.6'))
        self.assertEqual([r['kind'] for r in a.snapshot()['journal']],
                         ['fill', 'fill', 'cash_distribution', 'share_conversion', 'share_split', 'fill', 'fill'])
        self.assert_identity(a)

    def test_account_level_floor_ceil_and_exact_with_signed_cash(self):
        for rounding, expected_units in [('floor', 7), ('ceil', 8)]:
            with self.subTest(rounding=rounding):
                a = account('1100')
                buy(a, units=10)
                event = SyntheticAction('rounded', 1, 'share_conversion', D('3'), D('4'), rounding, ratio=D('.75'))
                record = a.apply_action(event)
                self.assertEqual(a.snapshot()['units'], expected_units)
                # Cash starts 1000: floor residual +2; ceil residual -2.
                self.assertEqual(a.snapshot()['cash'], D('1002') if rounding == 'floor' else D('998'))
                self.assertEqual(record['rounding_cash_adjustment'], D('2') if rounding == 'floor' else D('-2'))
                self.assert_identity(a)
        a = account()
        buy(a)
        exact = SyntheticAction('fractional', 1, 'share_split', D('3'), D('4'), 'exact', ratio=D('.75'))
        self.assert_atomic(a, lambda: a.apply_action(exact))
        zero = account('100')
        buy(zero)
        ceil = replace(exact, event_id='ceil', rounding='ceil')
        self.assert_atomic(zero, lambda: zero.apply_action(ceil))

    def test_same_account_flooring_not_independent_lot_rounding(self):
        a = account()
        buy(a, units=1, name='one')
        buy(a, units=1, session=2, name='two')
        event = SyntheticAction('merge', 2, 'share_conversion', D('6'), D('10'), 'floor', ratio=D('.6'))
        record = a.apply_action(event)
        self.assertEqual((a.snapshot()['units'], record['cash_delta']), (1, D('2')))
        self.assert_identity(a)

    def test_share_actions_do_not_unlock_lots_early(self):
        a = account(delay=3)
        buy(a, units=1, name='early')  # Unlock session 4.
        buy(a, units=1, session=2, name='late')  # Unlock session 5.
        event = SyntheticAction('round', 2, 'share_split', D('15'), D('10'), 'exact', ratio=D('1.5'))
        a.apply_action(event)
        self.assertEqual([(lot['units'], lot['unlock_session']) for lot in a.snapshot()['lots']], [(1, 4), (2, 5)])
        a.create_order(SyntheticDecision('early-sell', 2, 'sell', 1))
        a.create_order(SyntheticDecision('sell', 2, 'sell', 2))
        self.assert_atomic(a, lambda: a.accept_order('early-sell', 3))
        blocked = SyntheticFill('blocked', 'early-sell', 3, 1, D('10'), ZERO_FEES)
        self.assert_atomic(a, lambda: a.fill(blocked))
        a.accept_order('early-sell', 4)
        a.fill(replace(blocked, session=4))
        self.assert_atomic(a, lambda: a.accept_order('sell', 4))
        self.assert_atomic(a, lambda: a.fill(SyntheticFill('too-early', 'sell', 4, 2, D('10'), ZERO_FEES)))
        a.accept_order('sell', 5)
        a.fill(SyntheticFill('eligible', 'sell', 5, 2, D('10'), ZERO_FEES))
        self.assertEqual(a.snapshot()['units'], 0)
        self.assert_identity(a)

    def test_fill_action_replays_are_noops_and_conflicts_fail_atomically(self):
        a = account()
        order(a, 'buy', 0, 'buy', 10)
        event = SyntheticFill('f', 'buy', 1, 10, D('10'), ZERO_FEES)
        result = a.fill(event)
        action = SyntheticAction('action', 2, 'cash_distribution', D('10'), D('9'), 'exact', cash_per_unit=D('1'))
        action_result = a.apply_action(action)
        before = a.snapshot()
        self.assertEqual(result, a.fill(event))  # Old session is allowed only for an exact replay.
        self.assertEqual(action_result, a.apply_action(action))
        self.assertEqual(before, a.snapshot())
        self.assert_atomic(a, lambda: a.fill(replace(event, units=1)))
        self.assert_atomic(a, lambda: a.apply_action(replace(action, cash_per_unit=D('2'))))
        result['status'] = 'tampered'
        action_result['cash_delta'] = D('100000')
        self.assertEqual(a.fill(event)['status'], 'filled')
        self.assertEqual(a.apply_action(action)['cash_delta'], D('10'))

    def test_cancel_remainder_reject_and_terminal_state_machine(self):
        a = account()
        a.create_order(SyntheticDecision('no', 0, 'buy', 10))
        self.assertEqual(a.reject_order('no', 0, 'synthetic refusal')['status'], 'rejected')
        order(a, 'buy', 0, 'buy', 10)
        a.fill(SyntheticFill('partial', 'buy', 1, 4, D('10'), ZERO_FEES))
        self.assertEqual(a.cancel_order('buy', 1)['remaining_units'], 6)
        self.assertEqual(a.snapshot()['units'], 4)
        self.assert_atomic(a, lambda: a.fill(SyntheticFill('cancelled', 'buy', 2, 6, D('10'), ZERO_FEES)))
        self.assert_atomic(a, lambda: a.reject_order('buy', 1, 'late'))
        self.assert_atomic(a, lambda: a.accept_order('no', 1))
        self.assert_atomic(a, lambda: a.cancel_order('no', 1))
        self.assert_atomic(a, lambda: a.cancel_order('buy', 1))
        self.assert_identity(a)

    def test_later_session_required_monotonic_clock_and_strict_integer_sessions(self):
        a = account()
        order(a, 'buy', 2, 'buy', 1)
        event = SyntheticFill('f', 'buy', 2, 1, D('1'), ZERO_FEES)
        self.assert_atomic(a, lambda: a.fill(event))
        self.assert_atomic(a, lambda: a.fill(replace(event, session=1)))
        self.assert_atomic(a, lambda: a.create_order(SyntheticDecision('past', 1, 'buy', 1)))
        self.assert_atomic(a, lambda: a.accept_order('buy', True))
        self.assert_atomic(a, lambda: a.cancel_order('buy', 2.0))
        a.fill(replace(event, session=3))
        for value in [True, False, 1.0, D('1'), '1', -1]:
            with self.subTest(session=value), self.assertRaises(ValueError):
                SyntheticDecision('invalid', value, 'buy', 1)
        self.assert_identity(a)

    def test_buy_and_sell_lot_rules_are_explicit(self):
        a = account(lot_size=100, odd=False)
        self.assert_atomic(a, lambda: a.create_order(SyntheticDecision('bad', 0, 'buy', 1)))
        order(a, 'buy', 0, 'buy', 100)
        self.assert_atomic(a, lambda: a.fill(SyntheticFill('badfill', 'buy', 1, 50, D('1'), ZERO_FEES)))
        a.fill(SyntheticFill('full', 'buy', 1, 100, D('1'), ZERO_FEES))
        self.assert_atomic(a, lambda: a.create_order(SyntheticDecision('odd', 1, 'sell', 1)))
        event = SyntheticAction('split', 1, 'share_split', D('11'), D('10'), 'exact', ratio=D('1.1'))
        a.apply_action(event)
        self.assertEqual(a.snapshot()['units'], 110)
        b = account(lot_size=100, odd=True)
        buy(b, units=100, price='1')
        b.apply_action(event)
        order(b, 'odd', 1, 'sell', 10)
        b.fill(SyntheticFill('odd', 'odd', 2, 10, D('10'), ZERO_FEES))
        self.assertEqual(b.snapshot()['units'], 100)
        self.assert_identity(b)

    def test_acceptance_reserves_funding_and_units_without_oversubscription(self):
        a = account('10')
        order(a, 'one', 0, 'buy', 1)
        a.create_order(SyntheticDecision('two', 0, 'buy', 1))
        self.assert_atomic(a, lambda: a.accept_order('two', 0, cash_limit=D('10')))
        a.fill(SyntheticFill('one', 'one', 1, 1, D('10'), ZERO_FEES))
        self.assert_atomic(a, lambda: a.fill(SyntheticFill('two', 'two', 2, 1, D('10'), ZERO_FEES)))
        self.assertEqual(a.snapshot()['orders']['two']['status'], 'created')
        a.cancel_order('two', 1)
        a.create_order(SyntheticDecision('oversell', 1, 'sell', 2))
        self.assert_atomic(a, lambda: a.accept_order('oversell', 1))
        self.assert_atomic(a, lambda: a.fill(SyntheticFill('oversell', 'oversell', 2, 2, D('10'), ZERO_FEES)))

    def test_explicit_slippage_minimum_commission_and_cost_induced_cash_failure(self):
        a = account('100')
        order(a, 'buy', 0, 'buy', 10)
        f = SyntheticFill('f', 'buy', 1, 10, D('10'), SyntheticFees(D('0'), D('1'), D('0')))
        self.assert_atomic(a, lambda: a.fill(f))
        a.fill(replace(f, unit_price=D('9')))
        order(a, 'sell', 1, 'sell', 10)
        sell = SyntheticFill('sell', 'sell', 2, 10, D('9'), SyntheticFees(D('.01'), D('1'), D('.5')))
        a.fill(sell)
        row = a.snapshot()['journal'][-1]
        self.assertEqual((row['execution_unit_price'], row['gross'], row['commission']), (D('8.5'), D('85'), D('1')))
        self.assertEqual(a.snapshot()['cash'], D('93'))
        self.assert_identity(a)

    def test_nonpositive_net_sell_and_sell_commission_insufficiency_are_atomic(self):
        a = account('10')
        buy(a, units=1)
        order(a, 'sell', 1, 'sell', 1)
        bad = SyntheticFill('bad', 'sell', 2, 1, D('1'), SyntheticFees(D('0'), D('0'), D('1')))
        self.assert_atomic(a, lambda: a.fill(bad))
        too_costly = replace(bad, fees=SyntheticFees(D('0'), D('20'), D('0')))
        self.assert_atomic(a, lambda: a.fill(too_costly))

    def test_ca_rejects_unfinished_orders_and_bad_value_identities(self):
        a = account()
        buy(a)
        order(a, 'pending', 1, 'sell', 1)
        event = SyntheticAction('action', 2, 'cash_distribution', D('10'), D('9'), 'exact', cash_per_unit=D('1'))
        self.assert_atomic(a, lambda: a.apply_action(event))
        a.cancel_order('pending', 1)
        self.assert_atomic(a, lambda: a.apply_action(replace(event, unit_value_after=D('8'))))
        split = SyntheticAction('split', 2, 'share_split', D('10'), D('6'), 'exact', ratio=D('2'))
        self.assert_atomic(a, lambda: a.apply_action(split))
        a.apply_action(event)
        self.assert_identity(a)

    def test_zero_position_action_is_recorded_once_without_free_cash(self):
        a = account()
        event = SyntheticAction('empty', 0, 'cash_distribution', D('10'), D('9'), 'exact', cash_per_unit=D('1'))
        result = a.apply_action(event)
        self.assertEqual(result['cash_delta'], 0)
        a.apply_action(event)
        self.assertEqual(len(a.snapshot()['journal']), 1)
        self.assertEqual(a.snapshot()['cash'], D('1000'))

    def test_snapshots_and_all_return_values_are_defensive(self):
        a = account()
        created = a.create_order(SyntheticDecision('buy', 0, 'buy', 1))
        created['units'] = 999
        accepted = a.accept_order('buy', 0, cash_limit=D('100'))
        accepted['status'] = 'filled'
        snapshot = a.snapshot()
        snapshot['orders']['buy']['remaining_units'] = 0
        snapshot['events'].clear()
        a.fill(SyntheticFill('f', 'buy', 1, 1, D('10'), ZERO_FEES))
        snapshot = a.snapshot()
        snapshot['lots'][0]['units'] = 999
        snapshot['fills']['f']['result']['status'] = 'rejected'
        snapshot['journal'][0]['cash_delta'] = D('-99999')
        self.assertEqual(a.snapshot()['units'], 1)
        self.assertEqual(a.snapshot()['orders']['buy']['status'], 'filled')
        self.assert_identity(a)
        with self.assertRaises(FrozenInstanceError):
            ZERO_FEES.min_commission = D('999')

    def test_no_data_rows_paths_or_real_asset_symbols_are_accepted(self):
        a = account()
        for raw in [{'open': '10', 'close': '11'}, '/tmp/real.csv', [{'date': '2020-01-01'}], None]:
            self.assert_atomic(a, lambda raw=raw: a.create_order(raw))
            self.assert_atomic(a, lambda raw=raw: a.fill(raw))
            self.assert_atomic(a, lambda raw=raw: a.apply_action(raw))
        for symbol in ['sh510500', 'ETF', 'SYNTH.', 'SYNTH.510500', '', None]:
            with self.subTest(symbol=symbol), self.assertRaises(ValueError):
                SyntheticAccount(symbol=symbol, initial_cash=D('1'), rules=SyntheticRules(1, 0, True))

    def test_invalid_constructor_cash_rules_and_fees(self):
        for value in [1.0, 1, True, None, D('-1'), D('NaN'), D('Infinity')]:
            with self.subTest(cash=value), self.assertRaises(ValueError):
                SyntheticAccount(symbol='SYNTH.UNIT', initial_cash=value, rules=SyntheticRules(1, 0, True))
            for field in ['commission_rate', 'min_commission', 'slippage_per_unit']:
                args = dict(commission_rate=D('0'), min_commission=D('0'), slippage_per_unit=D('0'))
                args[field] = value
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    SyntheticFees(**args)
        for args in [(True, 0, True), (0, 0, True), (1.0, 0, True), (1, True, True), (1, -1, True), (1, 0, 1)]:
            with self.subTest(rules=args), self.assertRaises(ValueError):
                SyntheticRules(*args)
        with self.assertRaises(ValueError):
            SyntheticAccount(symbol='SYNTH.UNIT', initial_cash=D('1'), rules={})

    def test_invalid_events_and_empty_ids(self):
        valid_fill = SyntheticFill('f', 'o', 1, 1, D('1'), ZERO_FEES)
        valid_action = SyntheticAction('a', 1, 'share_split', D('1'), D('1'), 'exact', ratio=D('1'))
        for identity in ['', ' ', None, 1, True]:
            for field in ['fill_id', 'order_id']:
                with self.subTest(id=identity, field=field), self.assertRaises(ValueError):
                    replace(valid_fill, **{field: identity})
            with self.assertRaises(ValueError):
                replace(valid_action, event_id=identity)
            with self.assertRaises(ValueError):
                SyntheticDecision(identity, 0, 'buy', 1)
        for field, values in [('units', [True, 1.0, 0, -1]), ('unit_price', [0, 1.0, D('0'), D('-1'), D('NaN')]),
                              ('fees', [None, {}, 'zero']), ('session', [True, 1.0, -1])]:
            for value in values:
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    replace(valid_fill, **{field: value})
        for updates in [dict(kind='unknown'), dict(rounding='auto'), dict(ratio=D('0')), dict(ratio=1.0),
                        dict(unit_value_before=D('NaN')), dict(unit_value_after=D('0')),
                        dict(cash_per_unit=D('1'))]:
            with self.subTest(updates=updates), self.assertRaises(ValueError):
                replace(valid_action, **updates)
        for updates in [dict(ratio=None, kind='cash_distribution', cash_per_unit=D('0')),
                        dict(ratio=None, kind='cash_distribution', cash_per_unit=D('1'), rounding='ceil')]:
            with self.assertRaises(ValueError):
                replace(valid_action, **updates)
        for side in ['short', '', None, 1]:
            with self.assertRaises(ValueError):
                SyntheticDecision('bad', 0, side, 1)

    def test_unknown_duplicate_ids_and_overfill_leave_no_session_or_processed_id(self):
        a = account()
        order(a, 'o', 0, 'buy', 1)
        self.assert_atomic(a, lambda: a.create_order(SyntheticDecision('o', 3, 'buy', 1)))
        self.assert_atomic(a, lambda: a.accept_order('unknown', 4))
        self.assert_atomic(a, lambda: a.reject_order('unknown', 4, 'no'))
        self.assert_atomic(a, lambda: a.cancel_order('unknown', 4))
        self.assert_atomic(a, lambda: a.fill(SyntheticFill('missing', 'unknown', 4, 1, D('1'), ZERO_FEES)))
        self.assert_atomic(a, lambda: a.fill(SyntheticFill('over', 'o', 4, 2, D('1'), ZERO_FEES)))
        self.assert_atomic(a, lambda: a.reject_order('o', 4, ' '))
        self.assertEqual(a.snapshot()['session'], 0)
        self.assertEqual(a.snapshot()['fills'], {})
        a.fill(SyntheticFill('over', 'o', 1, 1, D('1'), ZERO_FEES))
        self.assert_identity(a)

    def test_decimal_precision_failure_is_atomic_not_silently_rounded(self):
        a = account('1000')
        order(a, 'buy', 0, 'buy', 1)
        event = SyntheticFill('f', 'buy', 1, 1, D('123.4567'), ZERO_FEES)
        with localcontext() as ctx:
            ctx.prec = 3
            self.assert_atomic(a, lambda: a.fill(event))
        self.assertEqual(a.snapshot()['fills'], {})
        a.fill(event)
        self.assert_identity(a)


if __name__ == '__main__':
    unittest.main()
