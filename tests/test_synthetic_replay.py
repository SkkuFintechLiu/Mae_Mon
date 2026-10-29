import copy
from decimal import Decimal, localcontext
import hashlib
import json
import unittest
from unittest.mock import patch

from marketlab.synthetic_account import SyntheticRules
from marketlab.synthetic_replay import SyntheticReplay, replay_events


D = Decimal
RULES = SyntheticRules(lot_size=1, sell_delay_sessions=1, allow_odd_lot_sell=True)
FEES = dict(commission_rate='0', min_commission='0', slippage_per_unit='0')


def event(sequence, event_kind, **payload):
    return dict(version=1, sequence=sequence, event_id=f'envelope-{sequence}', kind=event_kind, payload=payload)


def generated_events():
    return [
        event(1, 'create_order', order_id='buy', session=0, side='buy', units=10),
        event(2, 'accept_order', order_id='buy', session=0, cash_limit='110'),
        event(3, 'fill', fill_id='buy-a', order_id='buy', session=1, units=4, unit_price='10', fees=FEES),
        event(4, 'fill', fill_id='buy-b', order_id='buy', session=2, units=6, unit_price='10', fees=FEES),
        event(5, 'register_dividend', dividend_id='div', registration_session=2,
              ex_session=3, payment_session=5, cash_per_unit='1'),
        event(6, 'recognize_dividend', dividend_id='div', session=3),
        event(7, 'create_order', order_id='sell', session=3, side='sell', units=5),
        event(8, 'accept_order', order_id='sell', session=3, cash_limit=None),
        event(9, 'fill', fill_id='sell-a', order_id='sell', session=4, units=5, unit_price='10', fees=FEES),
        event(10, 'pay_dividend', dividend_id='div', session=5),
        event(11, 'action', event_id='split', session=6, kind='share_split', unit_value_before='10',
              unit_value_after='5', rounding='exact', ratio='2', cash_per_unit=None),
        event(12, 'create_order', order_id='cancel', session=6, side='buy', units=1),
        event(13, 'accept_order', order_id='cancel', session=6, cash_limit='6'),
        event(14, 'cancel_order', order_id='cancel', session=6),
        event(15, 'create_order', order_id='reject', session=6, side='buy', units=1),
        event(16, 'reject_order', order_id='reject', session=6, reason='generated rejection'),
    ]


def new_replay():
    return SyntheticReplay(symbol='SYNTH.REPLAY', initial_cash=D('1000'), rules=RULES)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


class ReplayParsingTests(unittest.TestCase):
    def test_generated_constructor_and_path_rejection(self):
        for symbol in ('sh510300', '510500', 'SYNTH./path'):
            with self.subTest(symbol=symbol), self.assertRaises(ValueError):
                SyntheticReplay(symbol=symbol, initial_cash=D('1000'), rules=RULES)
        for value in ('file.json', b'[]', {}, iter([])):
            with self.subTest(value=type(value).__name__), self.assertRaises(ValueError):
                replay_events(symbol='SYNTH.REPLAY', initial_cash=D('1000'), rules=RULES, events=value)
        for cash in (True, 1.0, '1000', D('NaN'), D('sNaN'), D('Infinity')):
            with self.subTest(cash=cash), self.assertRaises(ValueError):
                SyntheticReplay(symbol='SYNTH.REPLAY', initial_cash=cash, rules=RULES)
        self.assertEqual(new_replay().snapshot()['cash'], D('1000'))

    def test_every_kind_rejects_missing_extra_and_wrong_payload_types(self):
        replay = new_replay()
        for item in generated_events():
            before = replay.export_checkpoint()
            invalid = [dict(item, payload=dict(item['payload'], extra='forbidden'))]
            for key, value in item['payload'].items():
                invalid.append(dict(item, payload={k: v for k, v in item['payload'].items() if k != key}))
                wrong = True if type(value) in (int, str) or value is None else 'fees.json'
                invalid.append(dict(item, payload=dict(item['payload'], **{key: wrong})))
            for bad in invalid:
                with self.subTest(kind=item['kind'], payload=bad['payload']), self.assertRaises(ValueError):
                    replay.apply(bad)
                self.assertEqual(replay.export_checkpoint(), before)
            replay.apply(item)

    def test_envelope_and_payload_exact_types(self):
        original = generated_events()[0]
        bad = [None, [], 'events.json', dict(original, extra='field')]
        for key, values in [('version', [True, '1', 2, 1.0]), ('sequence', [True, 0, -1, 1.0]),
                            ('event_id', ['', ' ', 1]), ('kind', ['exec', None, 1]),
                            ('payload', ['data.csv', [], None])]:
            bad.extend(dict(original, **{key: value}) for value in values)
        bad.append({key: value for key, value in original.items() if key != 'event_id'})
        bad.append(dict(original, payload=dict(original['payload'], unknown=1)))
        bad.append(dict(original, payload=dict(original['payload'], session=True)))
        bad.append(dict(original, payload=dict(original['payload'], units=1.0)))
        bad.append(dict(original, payload=dict(original['payload'], order_id=1)))
        replay = new_replay()
        before = replay.export_checkpoint()
        for value in bad:
            with self.subTest(value=value), self.assertRaises(ValueError):
                replay.apply(value)
            self.assertEqual(replay.export_checkpoint(), before)

    def test_decimal_strings_and_nested_fees_fail_before_mutation(self):
        replay = new_replay()
        replay.apply(generated_events()[0])
        before = replay.export_checkpoint()
        for value in [True, 110, 110.0, D(110), 'NaN', 'Infinity', ' 110', '+110', '0110', '1e2', '']:
            bad = generated_events()[1]
            bad['payload']['cash_limit'] = value
            with self.subTest(value=value), self.assertRaises(ValueError):
                replay.apply(bad)
            self.assertEqual(replay.export_checkpoint(), before)
        replay.apply(generated_events()[1])
        before = replay.export_checkpoint()
        for change in ({'unit_price': 10.0}, {'fees': dict(FEES, other='0')},
                       {'fees': dict(FEES, min_commission=False)}, {'fees': 'fees.json'}):
            bad = generated_events()[2]
            bad['payload'].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                replay.apply(bad)
            self.assertEqual(replay.export_checkpoint(), before)

    def test_failed_command_and_gap_do_not_consume_sequence_or_id(self):
        replay = new_replay()
        first, accept, fill = generated_events()[:3]
        before = replay.export_checkpoint()
        with self.assertRaises(ValueError):
            replay.apply(accept)
        self.assertEqual(replay.export_checkpoint(), before)
        replay.apply(first)
        before = replay.export_checkpoint()
        bad = copy.deepcopy(accept)
        bad['payload']['cash_limit'] = None
        with self.assertRaises(ValueError):
            replay.apply(bad)
        self.assertEqual(replay.export_checkpoint(), before)
        replay.apply(accept)
        before = replay.export_checkpoint()
        bad = copy.deepcopy(fill)
        bad['payload']['session'] = 0
        with self.assertRaises(ValueError):
            replay.apply(bad)
        self.assertEqual(replay.export_checkpoint(), before)
        replay.apply(fill)
        self.assertEqual(replay.snapshot()['units'], 4)

    def test_even_post_commit_account_error_does_not_commit_wrapper(self):
        from marketlab.synthetic_account import SyntheticAccount
        replay = new_replay()
        for item in generated_events()[:2]:
            replay.apply(item)
        before = replay.export_checkpoint()
        original_fill = SyntheticAccount.fill

        def commit_then_fail(candidate, fill):
            original_fill(candidate, fill)
            raise ValueError('simulated late account failure')

        with patch.object(SyntheticAccount, 'fill', commit_then_fail), self.assertRaises(ValueError):
            replay.apply(generated_events()[2])
        self.assertEqual(replay.export_checkpoint(), before)
        replay.apply(generated_events()[2])
        self.assertEqual(replay.snapshot()['units'], 4)

    def test_decimal_precision_failure_is_atomic(self):
        replay = new_replay()
        for item in generated_events()[:2]:
            replay.apply(item)
        bad = copy.deepcopy(generated_events()[2])
        bad['payload'].update(units=3, unit_price='3.14', fees=dict(FEES, commission_rate='0.01'))
        before = replay.export_checkpoint()
        with localcontext() as context:
            context.prec = 3
            with self.assertRaises(ValueError):
                replay.apply(bad)
        self.assertEqual(replay.export_checkpoint(), before)
        replay.apply(bad)
        self.assertEqual(replay.snapshot()['units'], 3)

    def test_duplicate_and_conflicting_envelopes(self):
        replay = new_replay()
        first, accept = generated_events()[:2]
        original = replay.apply(first)
        replay.apply(accept)
        before = replay.export_checkpoint()
        self.assertEqual(replay.apply(copy.deepcopy(first)), original)
        self.assertEqual(replay.export_checkpoint(), before)
        conflicts = [dict(first, sequence=3), dict(first, event_id='unknown-old'),
                     dict(first, payload=dict(first['payload'], units=2)), dict(accept, sequence=3)]
        for value in conflicts:
            with self.subTest(value=value), self.assertRaises(ValueError):
                replay.apply(value)
            self.assertEqual(replay.export_checkpoint(), before)

    def test_new_envelope_cannot_alias_an_existing_business_fill(self):
        replay = new_replay()
        for item in generated_events()[:3]:
            replay.apply(item)
        alias = dict(generated_events()[2], sequence=4, event_id='new-envelope-same-fill')
        before = replay.export_checkpoint()
        with self.assertRaisesRegex(ValueError, 'alias'):
            replay.apply(alias)
        self.assertEqual(replay.export_checkpoint(), before)
        self.assertEqual(len(replay.snapshot()['events']), len(before['envelopes']))
        replay.apply(generated_events()[3])

    def test_caller_mutation_does_not_change_saved_envelopes_or_results(self):
        replay = new_replay()
        first = generated_events()[0]
        result = replay.apply(first)
        saved = replay.export_checkpoint()
        first['payload']['units'] = 300
        result['status'] = 'forged'
        exported = replay.export_checkpoint()
        exported['envelopes'].clear()
        snapshot = replay.snapshot()
        snapshot['cash'] = D(0)
        self.assertEqual(replay.export_checkpoint(), saved)


class ReplayLifecycleTests(unittest.TestCase):
    def test_append_whole_and_checkpoint_every_prefix_are_identical(self):
        events = generated_events()
        whole = replay_events(symbol='SYNTH.REPLAY', initial_cash=D('1000'), rules=RULES, events=events)
        appended = new_replay()
        for item in events:
            appended.apply(item)
            checkpoint = json.loads(json.dumps(appended.export_checkpoint()))
            restored = SyntheticReplay.restore(checkpoint)
            self.assertEqual(restored.snapshot(), appended.snapshot())
            self.assertEqual(restored.export_checkpoint(), checkpoint)
            appended = restored
        self.assertEqual(whole.snapshot(), appended.snapshot())
        self.assertEqual(whole.export_checkpoint(), appended.export_checkpoint())
        final = whole.snapshot()
        self.assertEqual((final['cash'], final['units'], final['receivables']), (D(960), 10, D(0)))
        self.assertEqual((final['cash_reserved'], final['units_reserved']), (D(0), 0))
        self.assertEqual(final['dividends']['div']['amount'], D(10))
        self.assertEqual(final['dividends']['div']['status'], 'paid')

    def test_every_lifecycle_envelope_can_replay_without_rollback(self):
        replay = new_replay()
        results = [replay.apply(item) for item in generated_events()]
        before = replay.export_checkpoint()
        for item, result in zip(generated_events(), results):
            self.assertEqual(replay.apply(item), result)
            self.assertEqual(replay.export_checkpoint(), before)
        restored = SyntheticReplay.restore(json.loads(json.dumps(before)))
        for item, result in zip(generated_events(), results):
            self.assertEqual(restored.apply(item), result)
        self.assertEqual(restored.export_checkpoint(), before)

    def test_receivables_are_not_buy_budget(self):
        replay = new_replay()
        for item in generated_events()[:6]:
            replay.apply(item)
        replay.apply(event(7, 'create_order', order_id='over-budget', session=3, side='buy', units=100))
        before = replay.export_checkpoint()
        with self.assertRaises(ValueError):
            replay.apply(event(8, 'accept_order', order_id='over-budget', session=3, cash_limit='905'))
        self.assertEqual(replay.export_checkpoint(), before)
        self.assertEqual((replay.snapshot()['cash'], replay.snapshot()['receivables']), (D(900), D(10)))

    def test_no_io_or_network_for_generated_replay(self):
        with patch('builtins.open', side_effect=AssertionError('filesystem forbidden')), \
                patch('socket.socket', side_effect=AssertionError('network forbidden')):
            replay = replay_events(symbol='SYNTH.REPLAY', initial_cash=D('1000'), rules=RULES,
                                   events=generated_events())
            restored = SyntheticReplay.restore(json.loads(json.dumps(replay.export_checkpoint())))
        self.assertEqual(restored.snapshot(), replay.snapshot())


class CheckpointTests(unittest.TestCase):
    def test_empty_and_decimal_exact_roundtrip(self):
        replay = SyntheticReplay(symbol='SYNTH.DECIMAL', initial_cash=D('123.45678901234567890123456789'),
                                 rules=RULES)
        checkpoint = json.loads(json.dumps(replay.export_checkpoint()))
        restored = SyntheticReplay.restore(checkpoint)
        self.assertEqual(restored.snapshot(), replay.snapshot())
        self.assertIs(type(restored.snapshot()['cash']), D)
        self.assertEqual(restored.export_checkpoint(), checkpoint)

    def test_strict_schema_and_header_checks(self):
        base = new_replay().export_checkpoint()
        invalid = ['checkpoint.json', None, dict(base, state={}), dict(base, format_version=True),
                   dict(base, envelopes={}), dict(base, prefix_sha256='z' * 64),
                   dict(base, snapshot_sha256='A' * 64)]
        for change in ({'initial_cash': 1000}, {'symbol': '510500'},
                       {'rules': dict(base['header']['rules'], lot_size=True)}, {'unknown': None}):
            invalid.append(dict(base, header=dict(base['header'], **change)))
        for value in invalid:
            with self.subTest(value=value), self.assertRaises(ValueError):
                SyntheticReplay.restore(value)

    def test_prefix_snapshot_and_header_tampering(self):
        replay = new_replay()
        for item in generated_events()[:2]:
            replay.apply(item)
        base = replay.export_checkpoint()
        changed = copy.deepcopy(base)
        changed['envelopes'][0]['payload']['units'] = 9
        with self.assertRaisesRegex(ValueError, 'prefix digest'):
            SyntheticReplay.restore(changed)
        changed['prefix_sha256'] = digest(changed['envelopes'])
        with self.assertRaisesRegex(ValueError, 'snapshot digest'):
            SyntheticReplay.restore(changed)
        for change in ({'snapshot_sha256': '0' * 64},
                       {'header': dict(base['header'], initial_cash='1001')},
                       {'header': dict(base['header'], symbol='SYNTH.OTHER')}):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, 'snapshot digest'):
                SyntheticReplay.restore(dict(base, **change))

    def test_rehashed_bad_prefix_still_fails_strict_replay(self):
        replay = new_replay()
        replay.apply(generated_events()[0])
        base = replay.export_checkpoint()
        prefixes = [[dict(base['envelopes'][0], sequence=2)], base['envelopes'] * 2,
                    [dict(base['envelopes'][0], unknown=1)],
                    [dict(base['envelopes'][0], payload=dict(base['envelopes'][0]['payload'], units=True))]]
        for prefix in prefixes:
            bad = dict(base, envelopes=prefix, prefix_sha256=digest(prefix))
            with self.subTest(prefix=prefix), self.assertRaises(ValueError):
                SyntheticReplay.restore(bad)


if __name__ == '__main__':
    unittest.main()
