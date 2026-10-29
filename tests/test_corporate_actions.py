import hashlib
import json
import re
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
from io import BytesIO

from marketlab.corporate_actions import parse_eastmoney, parse_sina_cash, snapshot, split_units


DIVIDENDS = '<table><tr><th>年份</th><th>权益登记日</th><th>除息日</th><th>每10份分红</th><th>分红发放日</th></tr><tr><td>2025年</td><td>2025-06-17</td><td>2025-06-18</td><td><span>每10份派现金0.8800元</span></td><td>2025-06-27</td></tr></table>'
SPLITS = '<table><tr><th>年份</th><th>拆分折算日</th><th>拆分类型</th><th>拆分折算比例</th></tr><tr><td>2022年</td><td>2022-08-26</td><td>份额分拆</td><td>1:1.1454</td></tr></table>'
SINA = 'var sh510300hfq=' + json.dumps({'data': [
    {'d': '2025-06-18', 'u': '0.757'}, {'d': '2024-01-18', 'u': '0.669'},
    {'d': '1900-01-01', 'u': '0'}]}) + '\n/* inert trailing comment */'


class CorporateActionsTests(unittest.TestCase):
    def test_split_units_uses_exact_ratio_and_per_holder_ceiling(self):
        converted = split_units(100, '1.14539')
        self.assertEqual(converted, {'before_units': 100, 'ratio': '1.14539',
                                     'exact_after_units': '114.53900', 'after_units': 115,
                                     'rounded_up_units': '0.46100'})
        self.assertEqual(split_units(100000, '1.14539')['after_units'], 114539)
        self.assertEqual(split_units(0, '1.14539')['after_units'], 0)

    def test_split_units_rejects_float_and_invalid_inputs(self):
        for units, ratio in ((-1, '1.14539'), (True, '1.14539'), (100, 1.14539),
                             (100, '0'), (100, 'NaN'), (100, '1e0')):
            with self.subTest(units=units, ratio=ratio), self.assertRaises(ValueError):
                split_units(units, ratio)

    def test_headers_not_table_position_cash_divided_by_ten_split_not_cash(self):
        dividends, splits = parse_eastmoney('<table><tr><td>unrelated</td></tr></table>' + SPLITS + DIVIDENDS)
        self.assertEqual(dividends, [{'registration_date': '2025-06-17', 'ex_date': '2025-06-18',
                                     'cash_per_unit': '0.0880', 'payment_date': '2025-06-27'}])
        self.assertEqual(splits[0]['reported_ratio'], '1:1.1454')
        self.assertEqual(splits[0]['status'], 'REQUIRES_ISSUER_AND_PRICE_VALIDATION')

    def test_safe_json_cumulative_delta_keeps_prior_baseline(self):
        self.assertEqual(parse_sina_cash(SINA, 'sh510300')[-1],
                         {'ex_date': '2025-06-18', 'cash_per_unit': '0.088'})
        for bad in [SINA + ';alert(1)', SINA.replace('var sh510300', 'var sh510500'),
                    SINA.replace('0.757', '0.500'), SINA.replace('1900-01-01', '2000-01-01')]:
            with self.assertRaises(ValueError):
                parse_sina_cash(bad, 'sh510300')

    def test_invalid_tables_amount_dates_and_duplicates_reject(self):
        for bad in [DIVIDENDS, DIVIDENDS + DIVIDENDS + SPLITS,
                    (DIVIDENDS + SPLITS).replace('0.8800元', '元'),
                    (DIVIDENDS + SPLITS).replace('2025-06-27', '2025-06-16'),
                    (DIVIDENDS + SPLITS).replace('1:1.1454', '1:0')]:
            with self.assertRaises(ValueError):
                parse_eastmoney(bad)

    def test_crosschecked_snapshot_immutable_and_not_integrated(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / 'actions'
            with patch('marketlab.corporate_actions.urlopen', side_effect=[BytesIO((DIVIDENDS + SPLITS).encode()), BytesIO(SINA.encode())]):
                manifest = snapshot('sh510300', '2025-01-01', '2025-12-31', output)
            self.assertEqual(manifest['execution_ledger_status'], 'NOT_INTEGRATED')
            self.assertEqual(len(manifest['files']), 3)
            self.assertEqual(len(json.loads((output / 'actions.json').read_text())['dividends']), 1)
            with self.assertRaises(FileExistsError):
                snapshot('sh510300', '2025-01-01', '2025-12-31', output)

    def test_source_disagreement_creates_no_snapshot(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / 'actions'
            with patch('marketlab.corporate_actions.urlopen', side_effect=[BytesIO((DIVIDENDS + SPLITS).encode()), BytesIO(SINA.replace('0.757', '0.758').encode())]):
                with self.assertRaisesRegex(ValueError, 'sources disagree'):
                    snapshot('sh510300', '2025-01-01', '2025-12-31', output)
            self.assertFalse(output.exists())


class IssuerActionSnapshotTests(unittest.TestCase):
    def test_cash_notice_eligibility_uses_record_date_close_register(self):
        root = Path(__file__).resolve().parents[1]
        snapshot = json.loads((root / 'data/actions/issuer_events.json').read_text(encoding='utf-8'))
        for event in snapshot['events']:
            if event['kind'] != 'cash_distribution':
                continue
            notice = root / event['issuer_notice']
            text = ''.join((notice.parent / 'announcement.txt').read_text(encoding='utf-8').split())
            with self.subTest(symbol=event['symbol'], registration_date=event['registration_date']):
                y, m, d = map(int, event['registration_date'].split('-'))
                self.assertRegex(text, rf'(?:权益登记日|{y}年{m}月{d}日)下午上海证券交易所交易结束后')
                self.assertIn('登记在册的本基金全体基金份额持有人', text)
                if event['registration_date'] in {'2018-01-22', '2019-01-15', '2019-12-10'}:
                    self.assertIn('权益登记日申购且当日未卖出本基金并于下一交易日在', text)

    def test_archived_issuer_dividend_terms_match_pdf_text_and_hashes(self):
        root = Path(__file__).resolve().parents[1]
        snapshot = json.loads((root / 'data/actions/issuer_events.json').read_text(encoding='utf-8'))
        self.assertEqual(snapshot['status'], 'ISSUER_NOTICES_ARCHIVED_NOT_LEDGER_READY')
        self.assertTrue(snapshot['not_for_backtest_until_complete'])
        events = snapshot['events']
        for event in events:
            if event.get('verification') != 'issuer_notice_archived':
                continue
            manifest_path = root / event['issuer_notice']
            manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
            if 'symbol' in manifest:
                self.assertEqual(manifest['symbol'], event['symbol'])
            pdf_path = manifest_path.parent / 'announcement.pdf'
            self.assertEqual(hashlib.sha256(pdf_path.read_bytes()).hexdigest(), manifest['pdf_sha256'])
            text_path = manifest_path.parent / 'announcement.txt'
            text_bytes = text_path.read_bytes()
            text_hash = manifest.get('text_sha256', manifest.get('extracted_text_sha256'))
            self.assertEqual(hashlib.sha256(text_bytes).hexdigest(), text_hash)
            if event['kind'] != 'cash_distribution':
                continue
            text = text_bytes.decode('utf-8')
            amount = re.search(r'本次分红方案（单位：元/10\s*份基金份额）\s*([0-9.]+)', text)
            self.assertIsNotNone(amount, manifest_path.parent)
            self.assertEqual(Decimal(amount.group(1)) / 10, Decimal(event['cash_per_unit_cny']))
            for label, field in (('权益登记日', 'registration_date'), ('除息日', 'ex_date'),
                                 ('现金红利发放日', 'payment_date')):
                year, month, day = event[field].split('-')
                self.assertRegex(text, rf'{label}\s*{year}\s*年\s*{int(month)}\s*月\s*{int(day)}\s*日')

    def test_2018_issuer_notice_covers_record_day_purchases_not_sold(self):
        root = Path(__file__).resolve().parents[1]
        notice = root / 'data/actions/sh510300/issuer/2018-01-17'
        manifest = json.loads((notice / 'manifest.json').read_text(encoding='utf-8'))
        self.assertEqual((notice / 'source_url.txt').read_text(encoding='utf-8').strip(), manifest['source_url'])
        text = (notice / 'announcement.txt').read_text(encoding='utf-8')
        self.assertRegex(text, r'(?s)权益登记日申购且当日未卖出本基金并\s*于下一交易日.*?登记在册')

    def test_snapshot_issuer_verification_totals_and_exact_split_terms(self):
        root = Path(__file__).resolve().parents[1]
        snapshot = json.loads((root / 'data/actions/issuer_events.json').read_text(encoding='utf-8'))
        events = snapshot['events']
        cash = [event for event in events if event['kind'] == 'cash_distribution']
        from marketlab.action_evidence import cash_dividend_totals
        self.assertEqual(cash_dividend_totals(snapshot, 'sh510300', start_date='2018-01-01',
                                              as_of_date='2025-12-31', root=root)['cash_per_unit_cny'], '0.5350')
        self.assertEqual(cash_dividend_totals(snapshot, 'sh510500', start_date='2013-02-06',
                                              as_of_date='2025-12-31', root=root)['cash_per_unit_cny'], '0.1780')
        self.assertEqual(sum(1 for e in cash if e['symbol'] == 'sh510300'
                              and e['verification'] == 'issuer_notice_archived'), 14)
        self.assertEqual(sum(1 for e in cash if e['symbol'] == 'sh510500'
                              and e['verification'] == 'issuer_notice_archived'), 4)
        self.assertEqual([e for e in cash if e['symbol'] == 'sh510300'
                          and e['verification'] != 'issuer_notice_archived'], [])
        split = next(e for e in events if e['kind'] == 'share_split')
        self.assertEqual(split['ratio'], '1.14539')
        self.assertEqual(split['fractional_units'], 'rounded_up_to_whole_share_per_holder')
        self.assertTrue(snapshot['coverage_gaps'])


if __name__ == '__main__':
    unittest.main()
