import unittest
from dataclasses import FrozenInstanceError, replace
from decimal import Decimal as D, localcontext

from marketlab.synthetic_account import (
    SyntheticAccount, SyntheticAction, SyntheticDecision, SyntheticDividend,
    SyntheticFees, SyntheticFill, SyntheticRules,
)


ZERO = SyntheticFees(D('0'), D('0'), D('0'))


def account(cash='1000', delay=0):
    return SyntheticAccount(symbol='SYNTH.SETTLEMENT', initial_cash=D(cash),
                            rules=SyntheticRules(1, delay, True))


def create(a, identity, units, session=0, side='buy'):
    return a.create_order(SyntheticDecision(identity, session, side, units))


def fill(a, identity, units, session, price='1', fees=ZERO, fill_id=None):
    return a.fill(SyntheticFill(fill_id or identity + '-fill', identity, session, units, D(price), fees))


def buy(a, identity='buy', units=10, session=1, price='10'):
    create(a, identity, units, session - 1)
    a.accept_order(identity, session - 1, cash_limit=a.snapshot()['available_cash'])
    return fill(a, identity, units, session, price)


class SyntheticSettlementTests(unittest.TestCase):
    def assert_ledger(self, a):
        s = a.snapshot()
        cash, units, receivables = s['initial_cash'], 0, D('0')
        for j in s['journal']:
            cash += j['cash_delta']
            units += j['units_delta']
            receivables += j['receivables_delta']
            self.assertEqual((cash, units, receivables),
                             (j['cash_balance'], j['units_balance'], j['receivables_balance']))
            self.assertGreaterEqual(cash, 0)
            self.assertGreaterEqual(units, 0)
            self.assertGreaterEqual(receivables, 0)
        self.assertEqual((cash, units, receivables), (s['cash'], s['units'], s['receivables']))
        reserved_cash = D('0')
        reserved_lots = {}
        for o in s['orders'].values():
            reserved_cash += o['cash_reserved']
            for lot_id, quantity in o['reserved_lots'].items():
                reserved_lots[lot_id] = reserved_lots.get(lot_id, 0) + quantity
            if o['status'] not in ('accepted', 'partially_filled'):
                self.assertEqual((o['cash_reserved'], o['reserved_lots']), (D('0'), {}))
            elif o['side'] == 'buy':
                spent = -sum((j['cash_delta'] for j in s['journal']
                              if j['kind'] == 'fill' and j['order_id'] == o['order_id']), D('0'))
                self.assertEqual(o['cash_limit'] - spent, o['cash_reserved'])
            else:
                self.assertEqual(sum(o['reserved_lots'].values()), o['remaining_units'])
        lots = {lot['lot_id']: lot for lot in s['lots']}
        for lot_id, quantity in reserved_lots.items():
            self.assertLessEqual(quantity, lots[lot_id]['units'])
            self.assertLessEqual(lots[lot_id]['unlock_session'], s['session'])
        self.assertEqual(s['cash_reserved'], reserved_cash)
        self.assertEqual(s['available_cash'], cash - reserved_cash)
        self.assertEqual(s['units_reserved'], sum(reserved_lots.values()))
        self.assertEqual(s['available_units'], sum(lot['units'] for lot in s['lots']
            if lot['unlock_session'] <= s['session']) - sum(reserved_lots.values()))
        self.assertEqual(units, sum(lot['units'] for lot in s['lots']))
        self.assertEqual(receivables, sum((d['amount'] for d in s['dividends'].values()
                                         if d['status'] == 'recognized'), D('0')))
        self.assertGreaterEqual(s['available_cash'], 0)
        self.assertGreaterEqual(s['available_units'], 0)

    def assert_atomic(self, a, call):
        before = a.snapshot()
        with self.assertRaises(ValueError):
            call()
        self.assertEqual(a.snapshot(), before)
        self.assert_ledger(a)

    def test_total_cost_budget_consumes_actual_fee_not_proportional_guess(self):
        a = account('100')
        create(a, 'buy', 10)
        a.accept_order('buy', 0, cash_limit=D('50'))
        fill(a, 'buy', 1, 1, '40', SyntheticFees(D('0'), D('5'), D('0')), 'partial')
        s = a.snapshot()
        self.assertEqual((s['cash'], s['cash_reserved'], s['available_cash']), (D('55'), D('5'), D('50')))
        self.assertEqual(s['orders']['buy']['remaining_units'], 9)
        # Spending 90% of budget on 10% of quantity is allowed, not predicted/allocated pro-rata.
        self.assert_atomic(a, lambda: fill(a, 'buy', 1, 3, '1', SyntheticFees(D('0'), D('5'), D('0')), 'too-much'))
        self.assertEqual(a.snapshot()['orders']['buy']['status'], 'partially_filled')
        a.cancel_order('buy', 1)
        self.assertEqual((a.snapshot()['cash_reserved'], a.snapshot()['available_cash']), (D('0'), D('55')))
        self.assert_ledger(a)

    def test_all_costs_count_and_full_fill_releases_unused_budget(self):
        a = account('100')
        create(a, 'buy', 2)
        a.accept_order('buy', 0, cash_limit=D('30'))
        fee = SyntheticFees(D('.1'), D('4'), D('1'))
        fill(a, 'buy', 1, 1, '10', fee, 'one')  # 11 principal + 4 minimum.
        self.assertEqual(a.snapshot()['cash_reserved'], D('15'))
        self.assert_atomic(a, lambda: fill(a, 'buy', 1, 2, '10', replace(fee, min_commission=D('5')), 'two'))
        fill(a, 'buy', 1, 2, '10', fee, 'two')
        self.assertEqual((a.snapshot()['cash'], a.snapshot()['cash_reserved']), (D('70'), D('0')))
        create(a, 'leftover', 1, 2)
        a.accept_order('leftover', 2, cash_limit=D('50'))
        fill(a, 'leftover', 1, 3, '1')
        self.assertEqual((a.snapshot()['cash'], a.snapshot()['available_cash']), (D('69'), D('69')))
        self.assertEqual(a.snapshot()['orders']['leftover']['cash_reserved'], D('0'))
        self.assert_ledger(a)

    def test_competing_buy_reservations_isolate_cash_and_release_on_reject(self):
        a = account('100')
        create(a, 'one', 1)
        create(a, 'two', 1)
        a.accept_order('one', 0, cash_limit=D('80'))
        self.assert_atomic(a, lambda: a.accept_order('two', 5, cash_limit=D('21')))
        a.accept_order('two', 0, cash_limit=D('20'))
        self.assertEqual((a.snapshot()['cash_reserved'], a.snapshot()['available_cash']), (D('100'), D('0')))
        self.assert_atomic(a, lambda: fill(a, 'one', 1, 3, '81'))
        a.reject_order('one', 0, 'generated refusal')
        self.assertEqual((a.snapshot()['cash_reserved'], a.snapshot()['available_cash']), (D('20'), D('80')))
        fill(a, 'two', 1, 1, '19')
        self.assertEqual(a.snapshot()['available_cash'], D('81'))
        self.assert_ledger(a)

    def test_buy_cap_strict_validation_and_created_order_has_no_reservation(self):
        a = account()
        create(a, 'buy', 1)
        for value in [None, True, 1, 1.0, '10', D('0'), D('-1'), D('NaN'), D('Infinity')]:
            with self.subTest(value=value):
                self.assert_atomic(a, lambda value=value: a.accept_order('buy', 5, cash_limit=value))
        self.assertEqual((a.snapshot()['cash_reserved'], a.snapshot()['session']), (D('0'), 0))
        a.accept_order('buy', 0, cash_limit=D('10'))
        self.assert_atomic(a, lambda: a.accept_order('buy', 1, cash_limit=D('10')))
        self.assert_ledger(a)

    def test_exact_lot_reservations_prevent_oversell_and_other_orders_cannot_take_them(self):
        a = account()
        buy(a, 'lot1', 3, 1, '1')
        buy(a, 'lot2', 4, 2, '1')
        create(a, 'sellA', 5, 2, 'sell')
        create(a, 'sellB', 3, 2, 'sell')
        a.accept_order('sellA', 2)
        self.assertEqual(a.snapshot()['orders']['sellA']['reserved_lots'], {'lot1-fill': 3, 'lot2-fill': 2})
        self.assert_atomic(a, lambda: a.accept_order('sellB', 5))
        a.cancel_order('sellB', 2)
        create(a, 'sellB2', 2, 2, 'sell')
        a.accept_order('sellB2', 2)
        self.assertEqual(a.snapshot()['orders']['sellB2']['reserved_lots'], {'lot2-fill': 2})
        fill(a, 'sellB2', 2, 3)
        self.assertEqual(a.snapshot()['orders']['sellA']['reserved_lots'], {'lot1-fill': 3, 'lot2-fill': 2})
        fill(a, 'sellA', 2, 3, fill_id='partial')
        self.assertEqual(a.snapshot()['orders']['sellA']['reserved_lots'], {'lot1-fill': 1, 'lot2-fill': 2})
        a.cancel_order('sellA', 3)
        self.assertEqual((a.snapshot()['units_reserved'], a.snapshot()['available_units']), (0, 3))
        create(a, 'rest', 3, 3, 'sell')
        a.accept_order('rest', 3)
        fill(a, 'rest', 3, 4)
        self.assertEqual(a.snapshot()['units'], 0)
        self.assert_ledger(a)

    def test_t_plus_acceptance_waits_for_unlocked_lots_and_no_sell_cash_cap(self):
        a = account(delay=2)
        buy(a, units=2)
        create(a, 'sell', 2, 1, 'sell')
        self.assert_atomic(a, lambda: a.accept_order('sell', 2))
        self.assert_atomic(a, lambda: a.accept_order('sell', 3, cash_limit=D('1')))
        a.accept_order('sell', 3)
        self.assertEqual((a.snapshot()['available_units'], a.snapshot()['units_reserved']), (0, 2))
        fill(a, 'sell', 2, 3)
        self.assert_ledger(a)

    def test_negative_net_sell_cannot_spend_another_buy_reservation(self):
        a = account('100')
        buy(a, units=10, price='1')
        create(a, 'future-buy', 1, 1)
        a.accept_order('future-buy', 1, cash_limit=D('90'))
        create(a, 'sell', 1, 1, 'sell')
        a.accept_order('sell', 1)
        costs = SyntheticFees(D('0'), D('2'), D('0'))
        self.assert_atomic(a, lambda: fill(a, 'sell', 1, 5, fees=costs))
        a.cancel_order('future-buy', 1)
        fill(a, 'sell', 1, 2, fees=costs)
        self.assertEqual((a.snapshot()['cash'], a.snapshot()['units']), (D('89'), 9))
        self.assert_ledger(a)

    def test_dividend_sale_before_ex_after_ex_later_buy_and_delayed_payment(self):
        a = account()
        buy(a)
        event = SyntheticDividend('div', 1, 3, 5, D('2'))
        result = a.register_dividend(event)
        self.assertEqual((result['registered_units'], result['amount']), (10, D('20')))
        self.assertEqual((a.snapshot()['cash'], a.snapshot()['receivables']), (D('900'), D('0')))
        create(a, 'sell-some', 2, 1, 'sell')
        a.accept_order('sell-some', 1)
        fill(a, 'sell-some', 2, 2, '10')
        buy(a, 'after-record', 3, 3, '10')
        cash_before = a.snapshot()['cash']
        a.recognize_dividend('div', 3)
        self.assertEqual((a.snapshot()['cash'], a.snapshot()['receivables']), (cash_before, D('20')))
        self.assertEqual(a.snapshot()['dividends']['div']['registered_units'], 10)
        create(a, 'sell-all', 11, 3, 'sell')
        a.accept_order('sell-all', 3)
        fill(a, 'sell-all', 11, 4, '8')
        self.assertEqual((a.snapshot()['units'], a.snapshot()['receivables']), (0, D('20')))
        cash_before = a.snapshot()['cash']
        total_before = cash_before + a.snapshot()['receivables']
        a.pay_dividend('div', 7)
        self.assertEqual((a.snapshot()['cash'], a.snapshot()['receivables']), (cash_before + D('20'), D('0')))
        self.assertEqual(a.snapshot()['cash'] + a.snapshot()['receivables'], total_before)
        self.assertEqual(a.snapshot()['dividends']['div']['status'], 'paid')
        self.assert_ledger(a)

    def test_sold_before_registration_has_no_entitlement_and_zero_events_still_idempotent(self):
        a = account()
        buy(a)
        create(a, 'sell', 10, 1, 'sell')
        a.accept_order('sell', 1)
        fill(a, 'sell', 10, 2, '10')
        event = SyntheticDividend('zero', 2, 3, 3, D('2'))
        a.register_dividend(event)
        self.assertEqual(a.snapshot()['dividends']['zero']['registered_units'], 0)
        a.recognize_dividend('zero', 3)
        a.pay_dividend('zero', 3)
        before = a.snapshot()
        a.register_dividend(event)
        a.recognize_dividend('zero', 3)
        a.pay_dividend('zero', 3)
        self.assertEqual(a.snapshot(), before)
        self.assertEqual(a.snapshot()['cash'], D('1000'))
        self.assert_ledger(a)

    def test_receivables_are_not_cash_or_spendable_buy_budget(self):
        a = account('100')
        buy(a)
        a.register_dividend(SyntheticDividend('div', 1, 2, 4, D('1')))
        a.recognize_dividend('div', 2)
        create(a, 'buy-later', 1, 2)
        self.assert_atomic(a, lambda: a.accept_order('buy-later', 2, cash_limit=D('10')))
        a.pay_dividend('div', 4)
        a.accept_order('buy-later', 4, cash_limit=D('10'))
        fill(a, 'buy-later', 1, 4, '9')
        self.assertEqual((a.snapshot()['cash'], a.snapshot()['receivables']), (D('1'), D('0')))
        self.assert_ledger(a)

    def test_lifecycle_replay_conflicts_and_early_or_missing_stage_are_atomic(self):
        a = account()
        buy(a)
        event = SyntheticDividend('div', 1, 3, 5, D('1'))
        self.assert_atomic(a, lambda: a.pay_dividend('div', 5))
        self.assert_atomic(a, lambda: a.recognize_dividend('div', 3))
        registration = a.register_dividend(event)
        self.assert_atomic(a, lambda: a.register_dividend(replace(event, cash_per_unit=D('2'))))
        self.assert_atomic(a, lambda: a.pay_dividend('div', 5))
        self.assert_atomic(a, lambda: a.recognize_dividend('div', 2))
        self.assert_atomic(a, lambda: a.recognize_dividend('div', 4))
        recognition = a.recognize_dividend('div', 3)
        self.assert_atomic(a, lambda: a.pay_dividend('div', 4))
        payment = a.pay_dividend('div', 6)
        before = a.snapshot()
        self.assertEqual(a.register_dividend(event), registration)
        self.assertEqual(a.recognize_dividend('div', 3), recognition)
        self.assertEqual(a.pay_dividend('div', 6), payment)
        self.assertEqual(a.snapshot(), before)
        self.assert_atomic(a, lambda: a.recognize_dividend('div', 4))
        self.assert_atomic(a, lambda: a.pay_dividend('div', 7))
        self.assert_atomic(a, lambda: a.register_dividend(SyntheticDividend('late-reg', 2, 3, 4, D('1'))))
        self.assertEqual(a.snapshot()['session'], 6)

    def test_multiple_dividends_independent_locks_and_no_auto_schedule(self):
        a = account()
        buy(a)
        a.register_dividend(SyntheticDividend('one', 1, 2, 3, D('1')))
        a.register_dividend(SyntheticDividend('two', 1, 2, 4, D('2')))
        a.recognize_dividend('one', 2)
        a.recognize_dividend('two', 2)
        self.assertEqual(a.snapshot()['receivables'], D('30'))
        create(a, 'clock', 1, 3)
        a.cancel_order('clock', 3)
        self.assertEqual((a.snapshot()['receivables'], a.snapshot()['cash']), (D('30'), D('900')))
        a.pay_dividend('one', 3)
        self.assertEqual((a.snapshot()['receivables'], a.snapshot()['cash']), (D('20'), D('910')))
        a.pay_dividend('two', 4)
        self.assertEqual((a.snapshot()['receivables'], a.snapshot()['cash']), (D('0'), D('930')))
        self.assert_ledger(a)

    def test_staged_and_legacy_action_ids_cannot_overlap_in_either_direction(self):
        for staged_first in [True, False]:
            a = account()
            buy(a)
            staged = SyntheticDividend('same', 1, 2, 3, D('1'))
            legacy = SyntheticAction('same', 1, 'cash_distribution', D('10'), D('9'), 'exact', cash_per_unit=D('1'))
            if staged_first:
                a.register_dividend(staged)
                self.assert_atomic(a, lambda: a.apply_action(legacy))
            else:
                a.apply_action(legacy)
                self.assert_atomic(a, lambda: a.register_dividend(staged))

    def test_pending_dividends_block_share_actions_but_paid_allows_them(self):
        a = account()
        buy(a)
        a.register_dividend(SyntheticDividend('div', 1, 2, 3, D('1')))
        split = SyntheticAction('split', 1, 'share_split', D('10'), D('5'), 'exact', ratio=D('2'))
        self.assert_atomic(a, lambda: a.apply_action(split))
        conversion = replace(split, event_id='conversion', kind='share_conversion')
        self.assert_atomic(a, lambda: a.apply_action(conversion))
        a.recognize_dividend('div', 2)
        self.assert_atomic(a, lambda: a.apply_action(replace(split, session=2)))
        a.pay_dividend('div', 3)
        a.apply_action(replace(split, session=3))
        self.assertEqual(a.snapshot()['units'], 20)
        self.assert_ledger(a)

    def test_dividend_validation_immutable_inputs_and_defensive_stage_results(self):
        valid = SyntheticDividend('div', 1, 2, 3, D('1'))
        for field, values in [('dividend_id', ['', ' ', None, 1]),
                              ('registration_session', [True, -1, 1.0, '1', 2]),
                              ('ex_session', [True, 1, 4]), ('payment_session', [True, 1]),
                              ('cash_per_unit', [True, 1, 1.0, D('0'), D('-1'), D('NaN'), D('Infinity')])]:
            for value in values:
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    replace(valid, **{field: value})
        with self.assertRaises(FrozenInstanceError):
            valid.cash_per_unit = D('2')
        a = account()
        buy(a)
        for raw in [None, {}, '/tmp/data.csv']:
            self.assert_atomic(a, lambda raw=raw: a.register_dividend(raw))
        result = a.register_dividend(valid)
        result['registered_units'] = 999
        snapshot = a.snapshot()
        snapshot['dividends']['div']['amount'] = D('999')
        snapshot['orders']['buy']['cash_limit'] = D('999999')
        snapshot['dividends']['div']['stages']['registration']['result']['amount'] = D('999')
        self.assertEqual(a.register_dividend(valid)['amount'], D('10'))
        a.recognize_dividend('div', 2)['amount'] = D('999')
        self.assertEqual(a.recognize_dividend('div', 2)['amount'], D('10'))
        for bad_id in ['', None, 2]:
            self.assert_atomic(a, lambda bad_id=bad_id: a.pay_dividend(bad_id, 3))
        for bad_session in [True, 3.0, -1, '3']:
            self.assert_atomic(a, lambda bad_session=bad_session: a.pay_dividend('div', bad_session))
        a.pay_dividend('div', 3)['cash_delta'] = D('999')
        self.assertEqual(a.pay_dividend('div', 3)['cash_delta'], D('10'))
        self.assert_ledger(a)

    def test_precision_failure_during_dividend_registration_recognition_payment_is_atomic(self):
        a = account('100')
        buy(a, units=1, price='1')
        long_rate = SyntheticDividend('long', 1, 2, 3, D('1.2345'))
        with localcontext() as ctx:
            ctx.prec = 3
            self.assert_atomic(a, lambda: a.register_dividend(long_rate))
        a.register_dividend(SyntheticDividend('one', 1, 2, 3, D('98')))
        a.register_dividend(SyntheticDividend('two', 1, 2, 3, D('5')))
        a.recognize_dividend('one', 2)
        with localcontext() as ctx:
            ctx.prec = 2
            self.assert_atomic(a, lambda: a.recognize_dividend('two', 2))
        a.recognize_dividend('two', 2)
        with localcontext() as ctx:
            ctx.prec = 2
            before = a.snapshot()
            with self.assertRaises(ValueError):
                a.pay_dividend('one', 3)
            self.assertEqual(a.snapshot(), before)
        a.pay_dividend('one', 3)
        a.pay_dividend('two', 3)
        self.assert_ledger(a)

    def test_reservation_and_fill_replays_do_not_restore_consumed_budget_or_lots(self):
        a = account('100')
        create(a, 'buy', 2)
        a.accept_order('buy', 0, cash_limit=D('50'))
        event = SyntheticFill('first', 'buy', 1, 1, D('10'), ZERO)
        a.fill(event)
        a.cancel_order('buy', 1)
        before = a.snapshot()
        self.assertEqual(a.fill(event)['cash_reserved'], D('40'))
        self.assertEqual(a.snapshot(), before)
        create(a, 'sell', 1, 1, 'sell')
        a.accept_order('sell', 1)
        sell = SyntheticFill('sell', 'sell', 2, 1, D('10'), ZERO)
        a.fill(sell)
        before = a.snapshot()
        a.fill(sell)
        self.assertEqual(a.snapshot(), before)
        self.assertEqual((before['units_reserved'], before['cash_reserved']), (0, D('0')))
        self.assert_ledger(a)


if __name__ == '__main__':
    unittest.main()
