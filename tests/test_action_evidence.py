import copy
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from marketlab.action_evidence import cash_dividend_totals, verify_event_evidence

ROOT = Path(__file__).resolve().parents[1]


class ActionEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.index = json.loads((ROOT / 'data/actions/issuer_events.json').read_text(encoding='utf-8'))

    def total(self, symbol='sh510300', start='2012-05-04', cutoff='2025-12-31'):
        return cash_dividend_totals(self.index, symbol, start_date=start, as_of_date=cutoff, root=ROOT)

    def test_all_promoted_events_have_distinct_identities_and_intact_primary_evidence(self):
        identities = set()
        for event in self.index['events']:
            self.assertNotIn(event['event_id'], identities)
            identities.add(event['event_id'])
            verify_event_evidence(event, root=ROOT)
        self.assertTrue(self.index['not_for_backtest_until_complete'])

    def test_cash_totals_are_cutoff_specific_and_2026_never_leaks_into_2025(self):
        self.assertEqual(self.total()['cash_per_unit_cny'], '0.7570')
        self.assertEqual(self.total(start='2014-01-01')['cash_per_unit_cny'], '0.7240')
        self.assertEqual(self.total(start='2018-01-01')['cash_per_unit_cny'], '0.5350')
        self.assertEqual(self.total(cutoff='2026-10-20')['cash_per_unit_cny'], '0.8800')
        self.assertFalse(self.total()['performance_permission_granted'])
        self.assertNotEqual(self.total()['event_ids'], self.total(cutoff='2026-10-20')['event_ids'])

    def test_registration_date_is_not_ex_date_and_unpaid_cash_is_separate(self):
        self.assertEqual(self.total(start='2026-01-01', cutoff='2026-01-16')['cash_per_unit_cny'], '0.0000')
        result = self.total(start='2026-01-01', cutoff='2026-01-19')
        self.assertEqual(result['cash_per_unit_cny'], '0.1230')
        self.assertEqual(result['paid_by_as_of_per_unit_cny'], '0.0000')
        self.assertEqual(self.total(start='2026-01-01', cutoff='2026-01-27')['paid_by_as_of_per_unit_cny'], '0.1230')

    def test_510500_historical_cutoffs_exclude_later_dividends(self):
        self.assertEqual(self.total('sh510500', '2013-02-06')['cash_per_unit_cny'], '0.1780')
        self.assertEqual(self.total('sh510500', '2013-02-06', '2026-01-16')['cash_per_unit_cny'], '0.2400')
        self.assertEqual(self.total('sh510500', '2013-02-06', '2026-10-20')['cash_per_unit_cny'], '0.3890')

    def test_duplicate_cash_and_invalid_or_unbounded_windows_fail_closed(self):
        self.index['events'].append(copy.deepcopy(next(e for e in self.index['events'] if e['kind'] == 'cash_distribution')))
        with self.assertRaisesRegex(ValueError, 'duplicate'):
            self.total()
        self.index['events'].pop()
        for start, cutoff in [('2026-01-01', '2025-12-31'), ('2012-01-01', '2027-01-01'), ('2012-1-1', '2025-12-31')]:
            with self.subTest(start=start, cutoff=cutoff), self.assertRaises(ValueError):
                self.total(start=start, cutoff=cutoff)
        with self.assertRaises(TypeError):
            cash_dividend_totals(self.index, 'sh510300', root=ROOT)

    def test_secondary_evidence_and_changed_dates_amount_or_url_are_rejected(self):
        event = next(e for e in self.index['events'] if e['symbol'] == 'sh510300' and e.get('ex_date') == '2014-01-21')
        for changes in ({'evidence_grade': 'secondary'}, {'ex_date': '2014-01-20'},
                        {'cash_per_unit_cny': '0.0490'}, {'announcement_url': 'https://example.invalid/not-a-notice'},
                        {'original_sha256': '0' * 64}, {'issuer_notice': '../outside/manifest.json'}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                verify_event_evidence({**event, **changes}, root=ROOT)

    def test_tampered_original_or_text_is_detected_without_overwriting_originals(self):
        event = next(e for e in self.index['events'] if e.get('ex_date') == '2014-01-21')
        original = ROOT / event['issuer_notice']
        before = hashlib.sha256((original.parent / 'announcement.pdf').read_bytes()).hexdigest()
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / event['issuer_notice']
            target.parent.mkdir(parents=True)
            for name in ('manifest.json', 'announcement.pdf', 'announcement.txt'):
                (target.parent / name).write_bytes((original.parent / name).read_bytes())
            verify_event_evidence(event, root=folder)
            (target.parent / 'announcement.txt').write_text('tampered', encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'text hash'):
                verify_event_evidence(event, root=folder)
        self.assertEqual(hashlib.sha256((original.parent / 'announcement.pdf').read_bytes()).hexdigest(), before)

    def test_conversion_and_split_remain_separate_without_inferred_price_formula(self):
        conversion = [e for e in self.index['events'] if e['kind'] == 'share_conversion']
        split = [e for e in self.index['events'] if e['kind'] == 'share_split']
        self.assertEqual(len(conversion), 1)
        self.assertEqual(len(split), 1)
        self.assertEqual(conversion[0]['processing_date'], '2015-04-14')
        self.assertEqual(split[0]['processing_date'], '2022-08-26')
        self.assertEqual(split[0]['ratio'], '1.14539')
        self.assertNotIn('price_adjustment_formula', conversion[0])
        self.assertNotEqual(conversion[0]['event_id'], split[0]['event_id'])
        with self.assertRaisesRegex(ValueError, 'share ratio'):
            verify_event_evidence({**conversion[0], 'conversion_ratio': '0.2803'}, root=ROOT)

    def test_derived_view_never_mislabels_conversion_as_split_or_cash(self):
        from unittest.mock import patch
        from marketlab.data_v2 import build_corporate_actions
        with patch('marketlab.data_v2._write'):
            view = build_corporate_actions()
        self.assertEqual(len(view['share_conversions']), 1)
        self.assertEqual(len(view['share_splits']), 1)
        conversion = next(e for e in view['events'] if e['kind'] == 'share_conversion')
        self.assertIn('not executable', conversion['price_scale_effect'])
        self.assertNotIn(conversion['event_id'], [e['event_id'] for e in view['ledger_cash_events']])


if __name__ == '__main__':
    unittest.main()
