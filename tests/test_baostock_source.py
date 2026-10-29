"""Offline SDK/protocol/socket doubles only: never contact BaoStock."""
import copy
from datetime import date, timedelta
import fcntl
import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from marketlab import baostock_source as source
from marketlab.data import load_snapshot


class FakeSocket:
    def __init__(self, *args):
        self.closed = False
        self.timeout = None
        self.address = None

    def settimeout(self, value):
        self.timeout = value

    def connect(self, address):
        self.address = address

    def close(self):
        self.closed = True


class BaoStockSourceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.policy = self.root / 'consent.json'
        self.policy.write_bytes(source.DEFAULT_CONSENT_PATH.read_bytes())
        self.budget = self.root / 'fixed-budget'
        self.lock = self.root / 'shared.lock'
        self.output = self.root / 'snapshot'
        self.patches = [patch.object(source, '_BUDGET_DIRECTORY', self.budget),
                        patch.object(source, '_LOCK_PATH', self.lock)]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)
        self.status = {}
        self.socket = FakeSocket()
        self.context = SimpleNamespace()
        self.constants = SimpleNamespace(MESSAGE_HEADER_LENGTH=0, MESSAGE_SPLIT='\x01',
                                         BAOSTOCK_SERVER_IP='public-api.baostock.com', BAOSTOCK_SERVER_PORT=10030)
        self.transport = SimpleNamespace(send_msg=self.send, SocketUtil=type('FakeUtil', (), {'connect': lambda s, key: None}))
        self.response = SimpleNamespace(fields=source.FIELDS.split(','), error_code='0', error_msg='success',
                                        data=[['2018-01-02', 'sh.510300', '4', '5', '3', '4.5', '4', '123', '456']],
                                        code='sh.510300', start_date=source.START, end_date=source.END,
                                        frequency='d', adjustflag='')
        self.bs = SimpleNamespace(login=self.login, query_history_k_data_plus=self.query)
        self.sdk = patch.object(source, '_load_sdk', return_value=(self.bs, self.context, self.transport, self.constants))
        self.load = self.sdk.start()
        self.addCleanup(self.sdk.stop)
        self.network = patch.object(source.socket, 'socket', return_value=self.socket)
        self.socket_factory = self.network.start()
        self.addCleanup(self.network.stop)

    def send(self, message):
        self.status.setdefault('messages', []).append(message)
        return 'offline SDK decoded response'

    def login(self):
        self.assertTrue((self.budget / 'sh.510300.json').exists() or (self.budget / 'sh.510500.json').exists())
        self.transport.SocketUtil().connect('0')
        self.transport.send_msg('login\x01anonymous\x01123456\x010\x01crc')
        return SimpleNamespace(error_code='0', error_msg='login success')

    def query(self, **params):
        self.status['params'] = params
        self.transport.send_msg('\x01'.join(['query_history_k_data_plus', 'anonymous', '1', '2000',
                                             params['code'], params['fields'], params['start_date'],
                                             params['end_date'], params['frequency'], params['adjustflag'], 'crc']))
        return self.response

    def download(self, symbol='sh.510300', output=None):
        return source.download(symbol, source.START, source.END, output or self.output, consent_path=self.policy)

    def change_policy(self, **changes):
        document = json.loads(self.policy.read_bytes())
        document.update(changes)
        self.policy.write_text(json.dumps(document))

    def test_success_original_units_and_load_snapshot(self):
        manifest = self.download()
        self.assertEqual(manifest['dataset_type'], 'ETF_OHLCV')
        self.assertEqual(manifest['symbol'], 'sh.510300')
        self.assertEqual(manifest['requested_adjustflag'], '3')
        self.assertEqual(manifest['server_adjustflag_echo'], '')
        self.assertFalse(manifest['missing_sessions_verified'])
        self.assertFalse(manifest['performance_ready'])
        bars, loaded = load_snapshot(self.output, consent_path=self.policy)
        self.assertEqual(bars[0]['volume'], 123)
        self.assertEqual(set(bars[0]), {'date', 'open', 'high', 'low', 'close', 'volume'})
        raw = json.loads((self.output / 'sdk_rows_original.json').read_bytes())
        self.assertEqual(raw['rows'], self.response.data)
        self.assertEqual(loaded, manifest)
        self.assertEqual(self.socket.timeout, 20)
        self.assertTrue(self.socket.closed)
        self.assertEqual(self.status['params']['frequency'], 'd')
        self.assertEqual(len(self.status['messages']), 2)
        result = json.loads((self.output / 'attempt_result.json').read_bytes())
        for key in ('login_calls', 'history_calls', 'connections', 'login_protocol_sends', 'history_protocol_sends'):
            self.assertEqual(result[key], 1)
        self.assertEqual((result['login_error_code'], result['login_error_msg']), ('0', 'login success'))
        self.assertEqual((result['history_error_code'], result['history_error_msg']), ('0', 'success'))
        self.assertEqual(result['returned_rows'], 1)

    def test_exact_scope_and_extended_flags_deny_before_side_effects(self):
        for symbol, start, end in [('sh510300', source.START, source.END), ('sh.510050', source.START, source.END),
                                   ('sh.510300', '2019-01-01', source.END)]:
            with self.subTest(symbol=symbol, start=start), self.assertRaises(ValueError):
                source.download(symbol, start, end, self.output, consent_path=self.policy)
        original = self.policy.read_bytes()
        for key, value in [('status', 'pending'), ('retry', True), ('fallback', True), ('commercial_use', True),
                           ('max_history_queries_per_symbol', True), ('max_login_sessions_per_symbol', 2),
                           ('concurrency', 2), ('performance', True), ('backtest', True),
                           ('paper_trading', True), ('live_trading', True), ('frequency', 'w'),
                           ('adjustflag', '2'), ('fields', 'date,close'), ('cross_source_reconciliation', True),
                           ('operator_purpose', 'commercial'), ('dataset_type', 'equity')]:
            self.policy.write_bytes(original)
            self.change_policy(**{key: value})
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.download()
        self.load.assert_not_called()
        self.socket_factory.assert_not_called()
        self.assertFalse(self.output.exists())
        self.assertFalse(self.budget.exists())

    def test_existing_output_refused_without_spending(self):
        self.output.mkdir()
        with self.assertRaises(FileExistsError):
            self.download()
        self.assertFalse(self.budget.exists())
        self.load.assert_not_called()

    def test_budget_cannot_reset_by_output_or_cwd_or_keyword(self):
        self.download()
        with self.assertRaisesRegex(ValueError, 'already consumed'):
            self.download(output=self.root / 'different-output')
        with self.assertRaises(TypeError):
            source.download('sh.510300', source.START, source.END, self.root / 'third',
                            consent_path=self.policy, budget_directory=self.root / 'new-budget')
        self.assertEqual(len(self.status['messages']), 2)
        self.assertFalse((self.root / 'different-output').exists())

    def test_failure_spends_budget_and_no_manifest(self):
        self.response.error_code = 'failed'
        self.response.error_msg = 'provider rejected history'
        with self.assertRaisesRegex(ValueError, 'history request failed'):
            self.download()
        self.assertFalse((self.output / 'manifest.json').exists())
        self.assertTrue((self.output / 'sdk_rows_original.json').exists())
        result = json.loads((self.output / 'attempt_result.json').read_bytes())
        self.assertEqual((result['history_error_code'], result['history_error_msg']),
                         ('failed', 'provider rejected history'))
        self.assertEqual(result['returned_rows'], 1)
        with self.assertRaisesRegex(ValueError, 'already consumed'):
            self.download(output=self.root / 'retry')
        self.assertEqual(len(self.status['messages']), 2)

    def test_login_failure_spends_budget_without_history(self):
        original = self.bs.login
        def failed():
            original()
            return SimpleNamespace(error_code='denied', error_msg='provider rejected login')
        self.bs.login = failed
        with self.assertRaisesRegex(ValueError, 'login failed'):
            self.download()
        self.assertEqual(len(self.status['messages']), 1)
        self.assertTrue((self.budget / 'sh.510300.json').exists())
        self.assertTrue(self.socket.closed)
        result = json.loads((self.output / 'attempt_result.json').read_bytes())
        self.assertEqual((result['login_error_code'], result['login_error_msg']),
                         ('denied', 'provider rejected login'))
        self.assertNotIn('history_error_code', result)

    def test_two_symbols_have_separate_fixed_reservations(self):
        self.download()
        self.response.code = 'sh.510500'
        self.response.data[0][1] = 'sh.510500'
        self.download('sh.510500', self.root / 'second')
        self.assertEqual(len(list(self.budget.iterdir())), 2)
        self.assertEqual(len(self.status['messages']), 4)

    def test_shared_lock_blocks_before_sdk_or_budget(self):
        with self.lock.open('w') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaises(BlockingIOError):
                self.download()
        self.load.assert_not_called()
        self.assertFalse(self.budget.exists())
        self.assertFalse(self.output.exists())

    def test_budget_symlink_cannot_create_new_ledger(self):
        target = self.root / 'other-ledger'
        target.mkdir()
        self.budget.symlink_to(target, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, 'symlinks'):
            self.download()
        self.assertEqual(list(target.iterdir()), [])
        self.load.assert_not_called()

    def test_consent_change_before_query_stops_after_login(self):
        original = self.bs.login
        def revoked():
            result = original()
            self.change_policy(status='pending')
            return result
        self.bs.login = revoked
        with self.assertRaises(ValueError):
            self.download()
        self.assertEqual(len(self.status['messages']), 1)
        self.assertFalse((self.output / 'manifest.json').exists())

    def test_malformed_rows_and_echo_rejected(self):
        good = copy.deepcopy(self.response)
        bad_cases = [('fields', ['date']), ('adjustflag', '2'), ('code', 'sh.510500'),
                     ('data', []), ('data', [good.data[0], good.data[0]]),
                     ('data', [['2026-01-01', *good.data[0][1:]]]),
                     ('data', [['2018-01-02', 'sh.510300', 'nan', *good.data[0][3:]]]),
                     ('data', [['2018-01-02', 'sh.510300', '4', '2', *good.data[0][4:]]])]
        for key, value in bad_cases:
            response = copy.deepcopy(good)
            setattr(response, key, value)
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                source._bars(response, {'code': 'sh.510300'})

    def test_single_first_page_accepts_1942_but_rejects_2000(self):
        template = self.response.data[0]
        self.response.data = [[(date(2018, 1, 1) + timedelta(days=n)).isoformat(), *template[1:]] for n in range(1942)]
        manifest = self.download()
        self.assertEqual(manifest['rows'], 1942)
        self.assertEqual(len(self.status['messages']), 2)
        self.response.data = [[(date(2018, 1, 1) + timedelta(days=n)).isoformat(), *template[1:]] for n in range(2000)]
        with self.assertRaisesRegex(ValueError, 'truncated'):
            source._bars(self.response, {'code': 'sh.510300'})

    def test_guard_rejects_second_history_or_other_protocol(self):
        original = self.bs.query_history_k_data_plus
        def twice(**params):
            original(**params)
            return original(**params)
        self.bs.query_history_k_data_plus = twice
        with self.assertRaisesRegex(ValueError, 'budget exhausted'):
            self.download()
        self.assertEqual(len(self.status['messages']), 2)
        self.assertFalse((self.output / 'manifest.json').exists())

    def test_fsync_reservation_before_login(self):
        real_fsync = source.os.fsync
        events = []
        def sync(fd):
            events.append('fsync')
            real_fsync(fd)
        original = self.bs.login
        def login():
            self.assertGreaterEqual(events.count('fsync'), 2)
            events.append('login')
            return original()
        self.bs.login = login
        with patch.object(source.os, 'fsync', side_effect=sync):
            self.download()
        self.assertLess(events.index('fsync'), events.index('login'))

    def test_bounded_socket_rejects_closed_and_oversized_stream(self):
        for value in (b'', b'x' * 8_000_001):
            delegate = SimpleNamespace(recv=lambda size: value)
            with self.subTest(size=len(value)), self.assertRaises(ConnectionError):
                source._BoundedSocket(delegate).recv(8192)

    def test_deadline_enabled_and_restored_without_global_socket_timeout(self):
        original = source.signal.getsignal(source.signal.SIGALRM)
        timeout = socket.getdefaulttimeout()
        alarm = source.signal.alarm
        with patch.object(source.signal, 'alarm', wraps=alarm) as calls:
            self.download()
        self.assertEqual(calls.call_args_list[0].args, (60,))
        self.assertEqual(calls.call_args_list[-1].args, (0,))
        self.assertEqual(source.signal.getsignal(source.signal.SIGALRM), original)
        self.assertEqual(socket.getdefaulttimeout(), timeout)

    def test_inflight_other_process_cannot_race_budget_with_new_output(self):
        original = self.bs.query_history_k_data_plus
        def query(**params):
            script = '''
from pathlib import Path
import sys
from marketlab import baostock_source as source
source._LOCK_PATH = Path(sys.argv[1])
source._BUDGET_DIRECTORY = Path(sys.argv[2])
try:
    source.download('sh.510300', source.START, source.END, sys.argv[3], consent_path=sys.argv[4])
except BlockingIOError:
    print('LOCKED_NO_NETWORK')
else:
    raise AssertionError('concurrent collector was not blocked')
'''
            completed = subprocess.run([sys.executable, '-c', script, str(self.lock), str(self.budget),
                                        str(self.root / 'racer'), str(self.policy)],
                                       capture_output=True, text=True, timeout=5)
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertEqual(completed.stdout.strip(), 'LOCKED_NO_NETWORK')
            self.assertFalse((self.root / 'racer').exists())
            return original(**params)
        self.bs.query_history_k_data_plus = query
        self.download()
        self.assertEqual(len(list(self.budget.iterdir())), 1)
        self.assertEqual(len(self.status['messages']), 2)

    def test_deadline_interrupt_is_failed_spent_attempt(self):
        def timeout(**params):
            source.signal.getsignal(source.signal.SIGALRM)(source.signal.SIGALRM, None)
        self.bs.query_history_k_data_plus = timeout
        with self.assertRaisesRegex(TimeoutError, 'deadline'):
            self.download()
        self.assertTrue(self.socket.closed)
        self.assertFalse((self.output / 'manifest.json').exists())
        result = json.loads((self.output / 'attempt_result.json').read_bytes())
        self.assertEqual(result['error_type'], 'TimeoutError')
        with self.assertRaisesRegex(ValueError, 'already consumed'):
            self.download(output=self.root / 'after-timeout')

    def test_reviewed_sdk_preflight_is_offline(self):
        # Real reviewed import and hash checks; the socket double must remain unused.
        self.sdk.stop()
        bs, context, transport, constants = source._load_sdk()
        self.assertEqual(constants.BAOSTOCK_PER_PAGE_COUNT, 2000)
        self.assertTrue(callable(bs.query_history_k_data_plus))
        self.socket_factory.assert_not_called()


if __name__ == '__main__':
    unittest.main()
