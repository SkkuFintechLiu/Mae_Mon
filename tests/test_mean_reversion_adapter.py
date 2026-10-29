"""Generated OHLC only; scenario adapters may never double-run an actual cell."""
from copy import deepcopy
from datetime import date, timedelta
import unittest
from unittest.mock import patch

from marketlab import mean_reversion_adapter as adapter
from marketlab.backtest import run_backtest
from marketlab.nonbreakout_strategy import _synthetic_bars, run_prototype


class MeanReversionAdapterTests(unittest.TestCase):
    def setUp(self):
        self.bars = _synthetic_bars([100 + i % 2 for i in range(60)] + [96, 96, 101, 101, 101, 101])
        self.start = self.bars[0]['date']

    def run_case(self, bars=None, scenario='primary', start=None):
        return adapter.run_scenario(self.bars if bars is None else bars,
                                    dict(adapter._SCENARIOS[scenario]), self.start if start is None else start)

    def test_primary_exact_metrics_trades_equity_config_and_signal_trace_parity(self):
        original = deepcopy(self.bars)
        run = self.run_case()
        prototype = run_prototype(self.bars, self.start)
        self.assertTrue(run['trades'])
        for key in prototype.keys() - {'prototype'}:
            self.assertEqual(run[key], prototype[key], key)
        self.assertEqual(run['adapter']['close_time_features'], prototype['prototype']['signals'])
        self.assertEqual(self.bars, original)
        self.assertTrue(run['adapter']['original_entry_signals'])
        self.assertEqual(run['adapter']['original_entry_signals'], run['adapter']['scheduled_entry_signals'])

    def test_single_engine_call_no_prototype_per_scenario(self):
        for name in adapter._SCENARIOS:
            with self.subTest(name=name), patch.object(adapter, 'run_backtest', wraps=run_backtest) as engine, \
                    patch('marketlab.nonbreakout_strategy.run_prototype', side_effect=AssertionError('double run')):
                run = self.run_case(scenario=name)
            engine.assert_called_once()
            args, kwargs = engine.call_args
            self.assertEqual(args[1]['reserve_ratio'], .70)
            self.assertEqual(args[1]['max_holding_days'], 5)
            self.assertEqual(kwargs['close_stop_fraction'], .03)
            self.assertTrue(all(type(flag) is bool for flag in kwargs['entry_signals']))
            self.assertEqual(kwargs['exit_signals'], [r['exit_signal'] for r in run['adapter']['close_time_features']])

    def test_cost_stress_adverse_prices_costs_and_equity(self):
        normal = self.run_case()
        stressed = self.run_case(scenario='cost_stress')
        self.assertEqual(normal['adapter']['original_entry_signals'], stressed['adapter']['original_entry_signals'])
        self.assertGreater(stressed['metrics']['total_cost'], normal['metrics']['total_cost'])
        self.assertLess(stressed['metrics']['ending_equity'], normal['metrics']['ending_equity'])
        self.assertGreater(stressed['trades'][0]['entry_price'], normal['trades'][0]['entry_price'])
        self.assertLess(stressed['trades'][0]['exit_price'], normal['trades'][0]['exit_price'])

    def test_entry_delay_preserves_origins_exit_features_and_tail_none(self):
        run = self.run_case(scenario='entry_delay_stress')
        original = self.run_case()
        self.assertEqual(run['adapter']['close_time_features'], original['adapter']['close_time_features'])
        first = run['adapter']['signal_ledger'][0]
        self.assertEqual(first, {'original_signal_date': self.bars[60]['date'],
                                 'scheduled_signal_date': self.bars[61]['date']})
        self.assertEqual(run['trades'][0]['entry_signal_date'], self.bars[61]['date'])
        self.assertEqual(run['trades'][0]['entry_date'], self.bars[62]['date'])
        self.assertEqual(run['trades'][0]['exit_signal_date'], self.bars[62]['date'])
        tail = self.run_case(self.bars[:61], scenario='entry_delay_stress')['adapter']
        self.assertEqual(tail['signal_ledger'], [{'original_signal_date': self.bars[60]['date'],
                                                'scheduled_signal_date': None}])
        self.assertEqual(tail['scheduled_entry_signals'], [])
        self.assertEqual(tail['original_entry_signals'], [self.bars[60]['date']])

    def test_future_prefix_causality_all_scenarios_without_terminal_confound(self):
        altered = deepcopy(self.bars)
        for bar in altered[64:]:
            bar.update(open=130, high=131, low=129, close=130, volume=7)
        for name in adapter._SCENARIOS:
            with self.subTest(name=name):
                before, after = self.run_case(scenario=name), self.run_case(altered, scenario=name)
                self.assertEqual(before['adapter']['close_time_features'][:64], after['adapter']['close_time_features'][:64])
                self.assertEqual(before['equity'][:64], after['equity'][:64])
                self.assertEqual([t for t in before['trades'] if t['exit_date'] < self.bars[64]['date']],
                                 [t for t in after['trades'] if t['exit_date'] < self.bars[64]['date']])
                for size in (20, 60, 61, 63):
                    truncated = self.run_case(self.bars[:size], scenario=name)
                    self.assertEqual(before['adapter']['close_time_features'][:size], truncated['adapter']['close_time_features'])
                    # A truncated final bar may force liquidation; compare only prior account prefixes.
                    self.assertEqual(before['equity'][:size - 1], truncated['equity'][:size - 1])

    def test_fixed_cap_stop_t1_and_no_hidden_prior_low(self):
        capped = _synthetic_bars([100 + i % 2 for i in range(60)] + [96, 96] + [95] * 6)
        trade = self.run_case(capped)['trades'][0]
        self.assertEqual(trade['reason'], 'max_holding_days')
        self.assertEqual(trade['holding_days'], 5)
        stopped = deepcopy(capped)
        stopped[61].update(open=96, close=92, high=96.5, low=91.5)
        stopped[62].update(open=91, close=91, high=91.5, low=90.5)
        stop = self.run_case(stopped)['trades'][0]
        self.assertEqual(stop['reason'], 'close_stop')
        self.assertEqual(stop['holding_days'], 2)
        self.assertGreater(stop['exit_date'], stop['entry_date'])

    def test_gap_exit_retry_and_terminal_valuation(self):
        blocked = deepcopy(self.bars)
        blocked[63].update(open=80, low=79)
        trade = self.run_case(blocked)['trades'][0]
        self.assertEqual(trade['exit_date'], self.bars[64]['date'])
        self.assertEqual(trade['exit_signal_date'], self.bars[62]['date'])
        terminal = self.run_case(self.bars[:63])['trades'][0]
        self.assertTrue(terminal['forced_liquidation'])
        self.assertEqual(terminal['reason'], 'end_of_data')
        self.assertFalse(self.run_case(self.bars[:62])['trades'])
        entry_blocked = deepcopy(self.bars)
        entry_blocked[61].update(open=80, low=79)
        blocked_run = self.run_case(entry_blocked)
        self.assertGreaterEqual(blocked_run['metrics']['skipped_entries'], 1)
        self.assertFalse(any(t['entry_date'] == self.bars[61]['date'] for t in blocked_run['trades']))

    def test_capital_cost_lots_and_window_gating(self):
        run = self.run_case()
        trade = run['trades'][0]
        self.assertEqual(trade['quantity'] % 100, 0)
        self.assertLessEqual(trade['quantity'] * trade['entry_price'] + trade['entry_commission'], 30000)
        self.assertGreater(trade['total_cost'], 0)
        gated = self.run_case(start=self.bars[62]['date'])
        self.assertEqual(gated['adapter']['original_entry_signals'], [])
        self.assertFalse(gated['trades'])
        self.assertEqual(self.run_case([])['metrics']['open_quantity'], 0)

    def test_scenario_strict_types_exact_keys_values_and_no_engine_on_rejection(self):
        cases = [None, [], 'primary', {}, {'id': 'unknown', 'slippage_bps': 5, 'extra_entry_delay_sessions': 0}]
        for field, bad in (('slippage_bps', True), ('slippage_bps', 5.),
                           ('extra_entry_delay_sessions', False), ('extra_entry_delay_sessions', 0.),
                           ('slippage_bps', 6), ('extra_entry_delay_sessions', 2), ('id', [])):
            cases.append({**adapter._SCENARIOS['primary'], field: bad})
        cases.append({**adapter._SCENARIOS['primary'], 'custom_search': 1})
        for scenario in cases:
            with self.subTest(scenario=scenario), patch.object(adapter, 'run_backtest') as engine:
                with self.assertRaises(ValueError):
                    adapter.run_scenario(self.bars, scenario, self.start)
                engine.assert_not_called()

    def test_invalid_iso_bars_maximum_and_single_call_at_limit(self):
        for start in (None, True, 2018, '2018-1-01', '2018-02-30', '2018-01-01T00:00:00'):
            with self.subTest(start=start), patch.object(adapter, 'run_backtest') as engine:
                with self.assertRaises(ValueError):
                    adapter.run_scenario(self.bars, adapter._SCENARIOS['primary'], start)
                engine.assert_not_called()
        invalid = [None, (), [dict(self.bars[0], close=True)], [dict(self.bars[0], volume=float('nan'))],
                   [self.bars[1], self.bars[0]], [self.bars[0], self.bars[0]]]
        for bars in invalid:
            with self.subTest(bars=bars), patch.object(adapter, 'run_backtest') as engine:
                with self.assertRaises(ValueError):
                    adapter.run_scenario(bars, adapter._SCENARIOS['primary'], self.start)
                engine.assert_not_called()
        oversized = _synthetic_bars([100.] * 1201)
        with patch.object(adapter, 'run_backtest') as engine:
            with self.assertRaisesRegex(ValueError, '1200'):
                self.run_case(oversized)
            engine.assert_not_called()
        self.assertEqual(len(self.run_case(oversized[:1200])['equity']), 1200)

    def test_verifier_is_synthetic_only_and_accounts_all_engine_calls(self):
        with patch.object(adapter, 'run_backtest', wraps=run_backtest) as scenario_engine, \
                patch('marketlab.nonbreakout_strategy.run_backtest', wraps=run_backtest) as prototype_engine:
            result = adapter.verify_scenarios()
        self.assertTrue(result['passed'])
        self.assertTrue(result['synthetic_only'])
        self.assertEqual(result['market_backtest_count'], 0)
        self.assertEqual(result['synthetic_runs'], scenario_engine.call_count + prototype_engine.call_count)
        self.assertGreaterEqual(len(result['checks']), 8)


if __name__ == '__main__':
    unittest.main()
