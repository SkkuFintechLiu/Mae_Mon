import hashlib
import json
import unittest
from pathlib import Path

from marketlab.exchange_days import parse_shfe

ROOT = Path(__file__).resolve().parents[1]


class CalendarPermissionEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.calendar = json.loads((ROOT / 'data/calendar_evidence/evidence.json').read_text(encoding='utf-8'))
        self.permission = json.loads((ROOT / 'data/permission_evidence/evidence.json').read_text(encoding='utf-8'))

    def test_archived_originals_and_permission_binding_are_intact(self):
        for index in (self.calendar, self.permission):
            for document in index['documents']:
                self.assertEqual(document['http_status'], 200, document['id'])
                for item in document['files']:
                    with self.subTest(file=item['file']):
                        self.assertEqual(hashlib.sha256((ROOT / item['file']).read_bytes()).hexdigest(), item['sha256'])
        binding = self.calendar['permission_index']
        self.assertEqual(hashlib.sha256((ROOT / binding['file']).read_bytes()).hexdigest(), binding['sha256'])

    def test_securities_and_futures_calendars_are_not_interchangeable_or_certified(self):
        self.assertFalse(self.calendar['missing_sessions_verified'])
        schedules = self.calendar['securities_notice_schedules']
        self.assertEqual({(s['market'], s['year']) for s in schedules},
                         {(market, year) for market in ('sse', 'szse') for year in range(2018, 2026)})
        for schedule in schedules:
            self.assertFalse(schedule['missing_sessions_verified'])
            dates = schedule['weekday_minus_documented_closures_dates']
            if schedule['year'] == 2019:
                self.assertNotIn('2019-05-02', dates)
                self.assertNotIn('2019-05-03', dates)
            if schedule['year'] == 2020:
                self.assertNotIn('2020-01-31', dates)
        self.assertEqual(self.calendar['futures']['market'], 'shfe')
        self.assertFalse(self.calendar['futures']['missing_sessions_verified'])
        self.assertIn('2018-08-20', self.calendar['futures']['frontend_calendar']['local_but_not_flagged_dates'])

    def test_october_24_historical_failure_is_preserved_but_parser_is_fixed(self):
        failure = self.calendar['failure_2018_10_24']
        raw = (ROOT / failure['raw_file']).read_bytes()
        self.assertEqual(hashlib.sha256(raw).hexdigest(), failure['sha256'])
        self.assertEqual(json.loads(raw)['o_curinstrument'][13]['DELIVERYMONTH'].strip(), '合计')
        self.assertTrue(failure['not_a_holiday'])
        self.assertFalse(failure['collector_fixed'])
        self.assertEqual(failure['parser_error'], 'OPENINTEREST is empty')
        rows = parse_shfe(raw)
        self.assertTrue(rows)
        self.assertTrue(all(row['contract'].isascii() for row in rows))
        self.assertNotEqual(hashlib.sha256((ROOT / failure['current_parser_file']).read_bytes()).hexdigest(),
                            failure['current_parser_sha256'])

    def test_versioned_fee_exception_does_not_automatically_grant_data_rights(self):
        self.assertEqual([r['effective_date'] for r in self.permission['rules']], ['2024-10-23', '2025-08-08'])
        self.assertEqual(self.permission['fee_exceptions']['article'], 45)
        self.assertTrue(self.permission['rights_register']['local_research_fee_exception_exists'])
        for field in ('automatic_grant', 'supplier_written_permission_found', 'redistribution_permission_confirmed',
                      'bulk_historical_retention_permission_confirmed', 'operator_assertion_is_supplier_authorization'):
            self.assertFalse(self.permission['rights_register'][field])


if __name__ == '__main__':
    unittest.main()
