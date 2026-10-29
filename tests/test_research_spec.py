"""Trust boundary and semantic checks for the fixed synthetic A9 program."""

import json
import unittest
from unittest.mock import patch

from marketlab.research_spec import _generated_bars, _trace, run_research_spec, validate_research_spec


SPEC = {'version': 1, 'experiment': 'future_path_invariance', 'future_close': 9}


class ResearchSpecTests(unittest.TestCase):
    def test_only_narrow_json_or_dict_is_accepted(self):
        self.assertEqual(validate_research_spec(json.dumps(SPEC)), SPEC)
        self.assertEqual(validate_research_spec(SPEC), SPEC)
        rejected = [
            None, [], 1, 'print("hello")', '{}', '[1]',
            '{"version":1,"version":1,"experiment":"future_path_invariance","future_close":9}',
            dict(SPEC, path='../data/runs'), dict(SPEC, imports=['os']),
            dict(SPEC, code='print(1)'), dict(SPEC, version=True),
            dict(SPEC, version=2), dict(SPEC, experiment='other'),
            dict(SPEC, future_close=True), dict(SPEC, future_close=8),
            dict(SPEC, future_close=11), dict(SPEC, future_close=9.0),
            dict(SPEC, future_close='9'),
        ]
        for bad in rejected:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                validate_research_spec(bad)

    def test_prefix_is_invariant_but_future_is_not_conflated(self):
        for close in (9, 10):
            with self.subTest(close=close):
                result = run_research_spec(dict(SPEC, future_close=close))
                self.assertEqual(result['mode'], 'SYNTHETIC_ONLY')
                self.assertTrue(result['fixture_checked'])
                self.assertTrue(result['future_changed'])
                self.assertTrue(result['prefix_decisions_equal'])
                self.assertTrue(result['prefix_events_equal'])
                self.assertTrue(result['verified'])
                self.assertEqual(result['prefix_decisions'], [(20, 'ENTRY_EXAMPLE', 'buy-20')])
                self.assertEqual(result['prefix_events'], 3)
                self.assertEqual(result['baseline_future_decisions'], [(22, 'EXIT_EXAMPLE', 'sell-22')])
                self.assertEqual(result['modified_future_decisions'], [])
                self.assertEqual(result['baseline_future_events'], 3)
                self.assertEqual(result['modified_future_events'], 0)
                self.assertFalse(result['real_data_loaded'])
                self.assertFalse(result['model_code_executed'])
                self.assertFalse(result['performance_computed'])
                self.assertFalse(result['parameter_search_performed'])
                self.assertEqual(result['network_calls'], 0)
                self.assertIn("'future_close': %s" % close, result['python_artifact'])
                self.assertEqual(run_research_spec(json.dumps(dict(SPEC, future_close=close))), result)

    def test_current_signal_changes_but_later_open_cannot_rewrite_prefix(self):
        baseline = _generated_bars()
        original_prefix, original_decisions, original_events = _trace(baseline)
        no_signal = _generated_bars()
        no_signal[20]['close'] = 10.0
        changed_prefix, _, _ = _trace(no_signal)
        self.assertNotEqual(changed_prefix, original_prefix)
        self.assertEqual(original_prefix[0], [(20, 'ENTRY_EXAMPLE', 'buy-20')])
        later_open = _generated_bars()
        later_open[23]['open'] = 6.0
        later_prefix, later_decisions, later_events = _trace(later_open)
        self.assertEqual(later_prefix, original_prefix)
        self.assertEqual(later_decisions, original_decisions)
        self.assertNotEqual(later_events, original_events)

    def test_no_io_network_or_dynamic_execution(self):
        with patch('marketlab.learning.load_snapshot', side_effect=AssertionError('real data')), \
             patch('builtins.open', side_effect=AssertionError('file IO')), \
             patch('builtins.exec', side_effect=AssertionError('exec')), \
             patch('builtins.eval', side_effect=AssertionError('eval')), \
             patch('builtins.compile', side_effect=AssertionError('compile')), \
             patch('socket.socket', side_effect=AssertionError('network')):
            self.assertTrue(run_research_spec(SPEC)['verified'])
            with self.assertRaises(ValueError):
                run_research_spec(dict(SPEC, code='__import__("os")'))


if __name__ == '__main__':
    unittest.main()
