"""One-attempt, fixed-scope BaoStock ETF daily learning snapshots; import is offline."""
from __future__ import annotations

import contextlib
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
import fcntl
import hashlib
import importlib
import json
import os
from pathlib import Path
import signal
import socket
import sys
import threading

from .data import validate_bars
from .data_authorization import check_data_access, consent_record, read_consent

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONSENT_PATH = ROOT / 'config/data_access_consent.baostock_system_learning_20261021.json'
# A caller's output directory must never reset a spent symbol's network budget.
_BUDGET_DIRECTORY = ROOT / 'runs/baostock_system_learning_20261021/collector/budget'
_LOCK_PATH = Path('/tmp/marketlab-baostock-anonymous.lock')
_AUDIT_DIRECTORY = ROOT / 'runs/baostock_learning_20261021'
_INVENTORY_SHA256 = '70ece43e121350d610bb03270e14cfd10e75b1a7e8431e7e4ef0d6dab3069869'
SYMBOLS = ('sh.510300', 'sh.510500')
START, END = '2018-01-01', '2025-12-31'
FIELDS = 'date,code,open,high,low,close,preclose,volume,amount'


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _save(path, value):
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False).encode()
    with path.open('xb') as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    return raw


def _scope(symbol, start, end, consent_path):
    if symbol not in SYMBOLS or (start, end) != (START, END):
        raise ValueError('only sh.510300/sh.510500 and exact 2018-01-01..2025-12-31 are authorized')
    raw, consent = read_consent(consent_path)
    check_data_access(consent, 'baostock', symbol, start, end)
    expected = {
        'symbols': list(SYMBOLS), 'data_start': START, 'data_end': END,
        'permitted_purposes': ['local_historical_research'],
        'dataset_type': 'ETF_OHLCV', 'operator_purpose': 'personal_noncommercial_system_learning',
        'frequency': 'd', 'adjustflag': '3', 'fields': FIELDS,
        'max_history_queries_per_symbol': 1, 'max_login_sessions_per_symbol': 1, 'concurrency': 1,
        'retry': False, 'fallback': False, 'commercial_use': False,
        'cross_source_reconciliation': False, 'performance': False, 'backtest': False,
        'optimization': False, 'paper_trading': False, 'live_trading': False,
        'external_model_processing': False,
    }
    for key, value in expected.items():
        if type(consent.get(key)) is not type(value) or consent[key] != value:
            raise ValueError(f'BaoStock learning consent scope mismatch: {key}')
    return raw, consent


def _load_sdk():
    """Use the previously reviewed local 0.9.4 tree, never an arbitrary installed package."""
    inventory = (_AUDIT_DIRECTORY / 'FILES_SHA256.json').read_bytes()
    if _sha(inventory) != _INVENTORY_SHA256:
        raise ValueError('reviewed SDK inventory changed')
    sdk_root = _AUDIT_DIRECTORY / 'sdk_source'
    prefix = 'runs/baostock_learning_20261021/sdk_source/'
    files = {record['path'][len(prefix):]: record['sha256']
             for record in json.loads(inventory)['new_files']
             if record['path'].startswith(prefix) and record['path'].endswith('.py')}
    if not files or {str(p.relative_to(sdk_root)) for p in sdk_root.rglob('*.py')} != set(files):
        raise ValueError('reviewed SDK file set changed')
    for name, digest in files.items():
        path = sdk_root / name
        if path.is_symlink() or _sha(path.read_bytes()) != digest:
            raise ValueError('reviewed SDK source changed')
    for name, module in tuple(sys.modules.items()):
        if name == 'baostock' or name.startswith('baostock.'):
            origin = Path(getattr(module, '__file__', '')).resolve()
            if not origin.is_relative_to(sdk_root.resolve()):
                raise ValueError('another BaoStock SDK is already loaded; use a fresh process')
    sys.path.insert(0, str(sdk_root))
    try:
        bs = importlib.import_module('baostock')
        context = importlib.import_module('baostock.common.context')
        transport = importlib.import_module('baostock.util.socketutil')
        constants = importlib.import_module('baostock.common.contants')
    finally:
        sys.path.pop(0)
    if (constants.BAOSTOCK_CLIENT_VERSION != '00.9.40'
            or constants.BAOSTOCK_SERVER_IP != 'public-api.baostock.com'
            or constants.BAOSTOCK_SERVER_PORT != 10030
            or hasattr(context, 'apiKey') or hasattr(context, 'default_socket')):
        raise ValueError('SDK is not a clean reviewed anonymous public API session')
    return bs, context, transport, constants


class _BoundedSocket:
    def __init__(self, delegate):
        self.delegate = delegate
        self.received = 0

    def send(self, payload):
        self.delegate.sendall(payload)
        return len(payload)

    def recv(self, size):
        payload = self.delegate.recv(size)
        self.received += len(payload)
        if not payload or self.received > 8_000_000:
            raise ConnectionError('empty or oversized BaoStock socket response')
        return payload

    def close(self):
        return self.delegate.close()


@contextlib.contextmanager
def _session_guard(context, transport, constants, destination, params, status):
    original_send, original_connect = transport.send_msg, transport.SocketUtil.connect
    old_handler = signal.getsignal(signal.SIGALRM)

    def deadline(signum, frame):
        raise TimeoutError('BaoStock single-attempt deadline reached')

    def connect(instance, api_key):
        if api_key != '0' or status['connections']:
            raise ValueError('only one anonymous public connection is authorized')
        status['connections'] += 1
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        context.default_socket = _BoundedSocket(sock)
        sock.settimeout(20)
        sock.connect((constants.BAOSTOCK_SERVER_IP, constants.BAOSTOCK_SERVER_PORT))

    def send(message):
        body = message[constants.MESSAGE_HEADER_LENGTH:].split(constants.MESSAGE_SPLIT)
        method = body[0]
        if method == 'login':
            if body[1:4] != ['anonymous', '123456', '0'] or status['login_protocol_sends']:
                raise ValueError('anonymous login budget exhausted or changed')
            status['login_protocol_sends'] += 1
        elif method == 'query_history_k_data_plus':
            expected = ['anonymous', '1', '2000', params['code'], FIELDS, START, END, 'd', '3']
            if body[1:10] != expected or status['history_protocol_sends']:
                raise ValueError('history request scope changed or budget exhausted; no pagination')
            status['history_protocol_sends'] += 1
        else:
            raise ValueError('unauthorized BaoStock protocol operation')
        reply = original_send(message)
        if method == 'query_history_k_data_plus' and reply is not None:
            with (destination / 'history_sdk_response.txt').open('x', encoding='utf-8') as stream:
                stream.write(reply)
        return reply

    transport.send_msg, transport.SocketUtil.connect = send, connect
    signal.signal(signal.SIGALRM, deadline)
    signal.alarm(60)
    try:
        yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, old_handler)
        transport.send_msg, transport.SocketUtil.connect = original_send, original_connect
        if hasattr(context, 'default_socket'):
            try:
                context.default_socket.close()
            finally:
                del context.default_socket
        if hasattr(context, 'user_id'):
            del context.user_id


def _bars(response, params):
    fields, rows = response.fields, response.data
    if fields != FIELDS.split(',') or not isinstance(rows, list) or not rows or len(rows) >= 2000:
        raise ValueError('empty, malformed or possibly truncated BaoStock first page')
    if (response.code, response.start_date, response.end_date, response.frequency) != (
            params['code'], START, END, 'd') or response.adjustflag not in ('', '3'):
        raise ValueError('server echo differs from authorized request')
    bars, seen = [], set()
    for row in rows:
        if (not isinstance(row, list) or len(row) != 9
                or any(not isinstance(value, str) or not value.strip() for value in row)):
            raise ValueError('missing or malformed BaoStock original field')
        day, code = row[:2]
        if (date.fromisoformat(day).isoformat() != day or not START <= day <= END
                or code != params['code'] or day in seen):
            raise ValueError('wrong symbol/date or duplicate BaoStock session')
        seen.add(day)
        try:
            numbers = [Decimal(value) for value in row[2:]]
        except InvalidOperation as error:
            raise ValueError('invalid BaoStock numeric field') from error
        if (any(not number.is_finite() for number in numbers)
                or any(number <= 0 for number in numbers[:5])
                or any(number < 0 for number in numbers[5:])):
            raise ValueError('nonfinite or invalid BaoStock numeric field')
        bars.append(dict(zip(('date', 'open', 'high', 'low', 'close', 'volume'),
                             (day, *map(float, numbers[:4]), float(numbers[5])))))
    bars.sort(key=lambda bar: bar['date'])
    validate_bars(bars)
    return bars


def download(symbol: str, start: str, end: str, output: str | Path, *,
             consent_path: str | Path = DEFAULT_CONSENT_PATH) -> dict:
    """Fetch one exact authorized symbol once; failed attempts also spend its fixed budget."""
    consent_bytes, consent = _scope(symbol, start, end, consent_path)
    destination = Path(output)
    if destination.exists() or destination.is_symlink():
        raise FileExistsError('snapshot output must not already exist')
    if threading.current_thread() is not threading.main_thread() or signal.getitimer(signal.ITIMER_REAL)[0]:
        raise ValueError('BaoStock collection requires an idle main-thread alarm')
    flags = os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW
    with os.fdopen(os.open(_LOCK_PATH, flags, 0o600), 'a+b') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        # Neither cwd, output nor an optional caller parameter selects this ledger.
        for parent in (_BUDGET_DIRECTORY, *_BUDGET_DIRECTORY.parents):
            if parent.is_symlink():
                raise ValueError('budget path must not contain symlinks')
        _BUDGET_DIRECTORY.mkdir(parents=True, exist_ok=True, mode=0o700)
        reservation = _BUDGET_DIRECTORY / f'{symbol}.json'
        if reservation.exists() or reservation.is_symlink():
            raise ValueError('BaoStock per-symbol attempt budget already consumed')
        bs, context, transport, constants = _load_sdk()
        if _scope(symbol, start, end, consent_path)[0] != consent_bytes:
            raise ValueError('BaoStock consent changed before reservation')
        destination.mkdir(parents=True, exist_ok=False, mode=0o700)
        params = dict(code=symbol, fields=FIELDS, start_date=start, end_date=end, frequency='d', adjustflag='3')
        status = dict(symbol=symbol, started_at_utc=datetime.now(timezone.utc).isoformat(),
                      status='ATTEMPT_RESERVED', login_calls=0, history_calls=0, connections=0,
                      login_protocol_sends=0, history_protocol_sends=0, retry=False, fallback=False)
        _save(reservation, {'request': params, 'output': str(destination.resolve()),
                            'consent_sha256': _sha(consent_bytes), **status})
        fd = os.open(_BUDGET_DIRECTORY, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        (destination / 'data_access_consent.json').write_bytes(consent_bytes)
        _save(destination / 'request.json', params)
        try:
            with (destination / 'sdk.log').open('x') as log, contextlib.redirect_stdout(log), contextlib.redirect_stderr(log):
                with _session_guard(context, transport, constants, destination, params, status):
                    if _scope(symbol, start, end, consent_path)[0] != consent_bytes:
                        raise ValueError('BaoStock consent changed before login')
                    status['login_calls'] = 1
                    login = bs.login()
                    status.update(login_error_code=login.error_code, login_error_msg=login.error_msg)
                    if login.error_code != '0':
                        raise ValueError('BaoStock anonymous login failed; no retry')
                    if _scope(symbol, start, end, consent_path)[0] != consent_bytes:
                        raise ValueError('BaoStock consent changed before history request')
                    status['history_calls'] = 1
                    response = bs.query_history_k_data_plus(**params)
                    status.update(history_error_code=response.error_code, history_error_msg=response.error_msg,
                                  returned_rows=len(response.data))
                    raw = _save(destination / 'sdk_rows_original.json', dict(fields=response.fields, rows=response.data,
                                error_code=response.error_code, error_msg=response.error_msg,
                                server_adjustflag_echo=getattr(response, 'adjustflag', None)))
                    if response.error_code != '0':
                        raise ValueError('BaoStock history request failed; no retry')
                    bars = _bars(response, params)
                    if status['login_protocol_sends'] != 1 or status['history_protocol_sends'] != 1:
                        raise ValueError('BaoStock expected exactly one login and history protocol send')
            if _scope(symbol, start, end, consent_path)[0] != consent_bytes:
                raise ValueError('BaoStock consent changed during collection')
            body = _save(destination / 'bars.json', bars)
            source = {'file': 'sdk_rows_original.json', 'sha256': _sha(raw), 'rows': len(response.data),
                      'url': 'tcp://public-api.baostock.com:10030', 'request': params}
            manifest = dict(symbol=symbol, provider='baostock', dataset_type='ETF_OHLCV', frequency='daily',
                            retrieved_at=datetime.now(timezone.utc).isoformat(), requested_start=start, requested_end=end,
                            first_date=bars[0]['date'], last_date=bars[-1]['date'], rows=len(bars),
                            adjustment='none_requested_unverified', requested_adjustflag='3',
                            server_adjustflag_echo=response.adjustflag, bars_sha256=_sha(body), sources=[source],
                            data_access_consent=consent_record(consent_bytes, consent),
                            volume_unit='unknown_raw_provider_unit', amount_unit='raw_provider_unit; documented CNY',
                            missing_sessions_verified=False, independence_verified=False,
                            performance_ready=False, backtest_authorized=False, external_model_upload=False,
                            sdk_version='0.9.4', sdk_inventory_sha256=_INVENTORY_SHA256,
                            limitations=['Personal noncommercial local learning only; no performance or trading.',
                                         'adjustflag3 requested; empty server echo does not prove adjustment behavior.',
                                         'ETF volume units unknown; original volume/amount retained without scaling.',
                                         'Calendar completeness and upstream independence not verified.',
                                         'Share splits/cash distributions unhandled; prices are not a total-return series.',
                                         'Single first page only; no retry, pagination, fallback or cross-source comparison.'])
            _save(destination / 'manifest.json', manifest)
            status['status'] = 'LEARNING_SNAPSHOT_SAVED'
            return manifest
        except BaseException as error:
            status.update(status='FAILED_STOPPED', error_type=type(error).__name__)
            raise
        finally:
            status['finished_at_utc'] = datetime.now(timezone.utc).isoformat()
            _save(destination / 'attempt_result.json', status)
