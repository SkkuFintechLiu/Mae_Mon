import copy
import json
import unittest

from marketlab.backtest import run_backtest
from marketlab.volatility_risk import _synthetic_bars


class PositionExecutionTests(unittest.TestCase):
    def setUp(self):
        self.bars = _synthetic_bars([.003, -.002] * 40)

    def test_legacy_default_unchanged(self):
        self.assertEqual(run_backtest(self.bars), run_backtest(self.bars, target_weights=None, execution_delay=1))

    def test_validation(self):
        for weights in ([.3], [float('nan')] * 80, [.31] * 80, [-.1] * 80, [True] * 80):
            with self.subTest(weights=weights[:1]), self.assertRaises(ValueError):
                run_backtest(self.bars, target_weights=weights)
        for delay in (0, -1, True, 1.5):
            with self.assertRaises(ValueError):
                run_backtest(self.bars, target_weights=[.3] * 80, execution_delay=delay)
        with self.assertRaises(ValueError):
            run_backtest(self.bars, execution_delay=2)
        with self.assertRaises(ValueError):
            run_backtest(self.bars, target_weights=[.3] * 80, entry_signals=[False] * 80)
        with self.assertRaises(ValueError):
            run_backtest(self.bars, target_weights=[.3] * 80, evaluation_start='bad')
        mixed = copy.deepcopy(self.bars)
        mixed[1]['symbol'] = 'ONE'
        mixed[2]['symbol'] = 'TWO'
        with self.assertRaises(ValueError):
            run_backtest(mixed, target_weights=[.3] * 80)

    def test_cost_reconciliation_and_budget(self):
        result = run_backtest(self.bars, target_weights=[.3] * 40 + [0.] * 40)
        fills = result['adjustment_fills']
        self.assertTrue(any(f['side'] == 'sell' for f in fills))
        cash, quantity = 100000., 0
        for fill in fills:
            sign = 1 if fill['side'] == 'buy' else -1
            cash -= sign * fill['quantity'] * fill['fill_price'] + fill['commission']
            quantity += sign * fill['quantity']
            self.assertAlmostEqual(cash, fill['cash_after'])
            self.assertEqual(quantity, fill['quantity_after'])
            self.assertEqual(fill['quantity'] % 100, 0)
            self.assertLessEqual(fill['quantity'] * fill['fill_price'], fill['adjustment_budget'] + 1e-8)
            if sign == 1:
                self.assertLessEqual(fill['quantity'] * fill['fill_price'] + fill['commission'], fill['adjustment_budget'] + 1e-8)
            else:
                self.assertLessEqual(fill['quantity'], fill['sellable_quantity_before'])
            self.assertGreaterEqual(fill['mfe'], 0)
            self.assertLessEqual(fill['mae'], 0)
        self.assertAlmostEqual(sum(f['commission'] for f in fills), result['metrics']['total_commission'])
        self.assertAlmostEqual(sum(f['slippage'] for f in fills), result['metrics']['total_slippage'])
        self.assertAlmostEqual(cash, result['daily'][-1]['cash'])
        self.assertEqual(quantity, result['daily'][-1]['quantity'])
        json.dumps(result, allow_nan=False)

    def test_t1_long_only_reserve_and_cap(self):
        result = run_backtest(self.bars, target_weights=[.3, .3, 0.] * 26 + [0., 0.])
        for point in result['daily']:
            self.assertGreaterEqual(point['cash'], 0)
            self.assertGreaterEqual(point['quantity'], 0)
            self.assertEqual(point['quantity'] % 100, 0)
        for fill in result['adjustment_fills']:
            if fill['side'] == 'buy':
                open_equity = fill['cash_after'] + fill['quantity_after'] * fill['reference_price']
                self.assertGreaterEqual(fill['cash_after'], .05 * open_equity)
                self.assertLessEqual(fill['quantity_after'] * fill['reference_price'], .3 * open_equity)
            else:
                self.assertLessEqual(fill['quantity'], fill['sellable_quantity_before'])

    def test_delay_and_evaluation_start(self):
        start = self.bars[30]['date']
        result = run_backtest(self.bars, target_weights=[.3] * 80, execution_delay=3, evaluation_start=start)
        self.assertTrue(all(p['quantity'] == 0 for p in result['daily'][:33]))
        self.assertEqual(result['adjustment_fills'][0]['fill_index'], 33)
        for fill in result['adjustment_fills']:
            self.assertEqual(fill['fill_index'] - fill['signal_index'], 3)

    def test_open_orders_ignore_same_day_final_ohlcv(self):
        weights = [.3] * 80
        original = run_backtest(self.bars, target_weights=weights)
        changed = copy.deepcopy(self.bars)
        changed[3].update(high=30., low=2., close=20., volume=0.)
        revised = run_backtest(changed, target_weights=weights)
        day = self.bars[3]['date']
        self.assertEqual([o for o in original['orders'] if o['date'] == day],
                         [o for o in revised['orders'] if o['date'] == day])
        self.assertTrue([o for o in original['orders'] if o['date'] == day])
        self.assertEqual(original['daily'][3]['cash'], revised['daily'][3]['cash'])

    def test_blocked_retry_and_prior_liquidity(self):
        changed = copy.deepcopy(self.bars)
        changed[2]['open_tradable'] = False
        changed[3]['volume'] = 0
        changed[5]['volume'] = 100
        changed[7].update(open=changed[6]['close'] * 1.11, high=changed[6]['close'] * 1.12)
        result = run_backtest(changed, target_weights=[.3] * 80)
        for index in (2, 4, 6, 7):
            self.assertEqual(result['daily'][index]['filled_quantity'], 0)
        self.assertGreater(result['daily'][8]['filled_quantity'], 0)

    def test_empty_and_tiny_cash_and_no_terminal_liquidation(self):
        self.assertEqual(run_backtest([], target_weights=[])['metrics']['ending_equity'], 100000.)
        self.assertEqual(run_backtest(self.bars, {'initial_cash': 100}, target_weights=[.3] * 80)['adjustment_fills'], [])
        result = run_backtest(self.bars, target_weights=[.3] * 80)
        self.assertGreater(result['metrics']['open_quantity'], 0)
        self.assertFalse(any(f.get('forced_liquidation') for f in result['trades']))

    def test_prefix_and_no_input_mutation(self):
        original = copy.deepcopy(self.bars)
        full = run_backtest(self.bars, target_weights=[.3] * 80)
        prefix = run_backtest(self.bars[:40], target_weights=[.3] * 40)
        self.assertEqual(full['daily'][:40], prefix['daily'])
        self.assertEqual([o for o in full['orders'] if o['date'] <= self.bars[39]['date']], prefix['orders'])
        self.assertEqual(original, self.bars)

    def test_passive_gap_breach_is_reported_not_guaranteed_repaired(self):
        changed = copy.deepcopy(self.bars)
        changed[60].update(open=20., high=21., low=9., close=20.)
        result = run_backtest(changed, target_weights=[.3] * 80)
        self.assertTrue(result['daily'][60]['passive_cap_breach'])
        self.assertEqual(result['daily'][60]['filled_quantity'], 0)

    def test_small_passive_cap_breach_overrides_band_to_attempt_repair(self):
        baseline = run_backtest(self.bars, target_weights=[.3] * 80)
        previous = baseline['daily'][59]
        reference = .305 * previous['cash'] / (previous['quantity'] * (1 - .305))
        changed = copy.deepcopy(self.bars)
        changed[60].update(open=reference, high=reference * 1.002, low=reference * .998, close=reference)
        result = run_backtest(changed, target_weights=[.3] * 80)
        orders = [o for o in result['orders'] if o['date'] == changed[60]['date']]
        self.assertEqual(len(orders), 1)
        self.assertEqual(orders[0]['side'], 'sell')
        self.assertTrue(result['daily'][60]['passive_cap_breach'])
        self.assertNotEqual(result['daily'][60]['execution_status'], 'within_band')


if __name__ == '__main__':
    unittest.main()
