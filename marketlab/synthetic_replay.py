"""Strict in-memory replay of fictional account events, with verified checkpoints.

No paths, data feeds or live persistence. Hashes detect corruption, not authorized
rewriting. Decimal strings use str(Decimal(value)) verbatim (finite, no whitespace).
This is a serial teaching ledger, not a concurrent transaction service or sandbox.
"""

from copy import deepcopy
from dataclasses import asdict
from decimal import Decimal, DecimalException
import hashlib
import json
import re

from . import synthetic_account as account


_SCHEMAS = {
    'create_order': {'order_id': 'str', 'session': 'int', 'side': 'str', 'units': 'int'},
    'accept_order': {'order_id': 'str', 'session': 'int', 'cash_limit': 'optional_decimal'},
    'reject_order': {'order_id': 'str', 'session': 'int', 'reason': 'str'},
    'cancel_order': {'order_id': 'str', 'session': 'int'},
    'fill': {'fill_id': 'str', 'order_id': 'str', 'session': 'int', 'units': 'int',
             'unit_price': 'decimal', 'fees': {'commission_rate': 'decimal',
             'min_commission': 'decimal', 'slippage_per_unit': 'decimal'}},
    'action': {'event_id': 'str', 'session': 'int', 'kind': 'str',
               'unit_value_before': 'decimal', 'unit_value_after': 'decimal',
               'rounding': 'str', 'ratio': 'optional_decimal', 'cash_per_unit': 'optional_decimal'},
    'register_dividend': {'dividend_id': 'str', 'registration_session': 'int',
                          'ex_session': 'int', 'payment_session': 'int', 'cash_per_unit': 'decimal'},
    'recognize_dividend': {'dividend_id': 'str', 'session': 'int'},
    'pay_dividend': {'dividend_id': 'str', 'session': 'int'},
}
_RULES = {'lot_size': 'int', 'sell_delay_sessions': 'int', 'allow_odd_lot_sell': 'bool'}


def _keys(value, keys):
    if type(value) is not dict or set(value) != set(keys):
        raise ValueError('object must have exactly the declared fields')


def _decimal(value):
    if type(value) is not str:
        raise ValueError('Decimal must be a canonical string, never a float or bool')
    try:
        parsed = Decimal(value)
    except DecimalException as exc:
        raise ValueError('invalid Decimal string') from exc
    if not parsed.is_finite() or str(parsed) != value:
        raise ValueError('Decimal must be a finite canonical string')
    return parsed


def _payload(value, schema):
    _keys(value, schema)
    parsed = {}
    for key, kind in schema.items():
        item = value[key]
        if type(kind) is dict:
            parsed[key] = _payload(item, kind)
        elif kind == 'decimal' or (kind == 'optional_decimal' and item is not None):
            parsed[key] = _decimal(item)
        elif kind == 'optional_decimal':
            parsed[key] = None
        else:
            expected = {'str': str, 'int': int, 'bool': bool}[kind]
            if type(item) is not expected:
                raise ValueError(f'{key} must be a strict {kind}')
            parsed[key] = item
    return parsed


def _envelope(value):
    _keys(value, ('version', 'sequence', 'event_id', 'kind', 'payload'))
    if type(value['version']) is not int or value['version'] != 1:
        raise ValueError('event version must be integer 1')
    if type(value['sequence']) is not int or value['sequence'] < 1:
        raise ValueError('sequence must be a positive integer')
    if type(value['event_id']) is not str or not value['event_id'].strip():
        raise ValueError('event_id must be a nonempty string')
    if type(value['kind']) is not str or value['kind'] not in _SCHEMAS:
        raise ValueError('unknown synthetic event kind')
    return _payload(value['payload'], _SCHEMAS[value['kind']])


def _jsonable(value):
    if type(value) is Decimal:
        if not value.is_finite():
            raise ValueError('nonfinite checkpoint Decimal')
        return str(value)
    if type(value) is dict:
        if any(type(key) is not str for key in value):
            raise ValueError('checkpoint keys must be strings')
        return {key: _jsonable(item) for key, item in value.items()}
    if type(value) is list:
        return [_jsonable(item) for item in value]
    if value is None or type(value) in (str, int, bool):
        return value
    raise ValueError('only JSON primitives and exact Decimal values are supported')


def _digest(value):
    body = json.dumps(_jsonable(value), sort_keys=True, separators=(',', ':'), allow_nan=False)
    return hashlib.sha256(body.encode('utf-8')).hexdigest()


class SyntheticReplay:
    def __init__(self, *, symbol: str, initial_cash: Decimal, rules: account.SyntheticRules):
        self._account = account.SyntheticAccount(symbol=symbol, initial_cash=initial_cash, rules=rules)
        self._header = _jsonable(dict(symbol=symbol, initial_cash=initial_cash, rules=asdict(rules)))
        self._envelopes = []
        self._results = {}

    def snapshot(self) -> dict:
        return self._account.snapshot()

    def apply(self, envelope: dict) -> dict:
        payload = _envelope(envelope)
        event_id = envelope['event_id']
        sequence = envelope['sequence']
        if event_id in self._results:
            if self._envelopes[self._results[event_id][0] - 1] != envelope:
                raise ValueError('event_id conflicts with an earlier envelope')
            return deepcopy(self._results[event_id][1])
        if sequence != len(self._envelopes) + 1:
            raise ValueError('new sequence must be the next contiguous integer')
        # shortcut: copy the small teaching account; no durable or concurrent transaction claims.
        candidate = deepcopy(self._account)
        kind = envelope['kind']
        if kind == 'create_order':
            result = candidate.create_order(account.SyntheticDecision(**payload))
        elif kind == 'accept_order':
            result = candidate.accept_order(payload['order_id'], payload['session'],
                                            cash_limit=payload['cash_limit'])
        elif kind == 'reject_order':
            result = candidate.reject_order(**payload)
        elif kind == 'cancel_order':
            result = candidate.cancel_order(**payload)
        elif kind == 'fill':
            payload['fees'] = account.SyntheticFees(**payload['fees'])
            result = candidate.fill(account.SyntheticFill(**payload))
        elif kind == 'action':
            result = candidate.apply_action(account.SyntheticAction(**payload))
        elif kind == 'register_dividend':
            result = candidate.register_dividend(account.SyntheticDividend(**payload))
        elif kind == 'recognize_dividend':
            result = candidate.recognize_dividend(**payload)
        else:
            result = candidate.pay_dividend(**payload)
        # A new envelope must advance the business ledger; exact envelope replays returned above.
        if len(candidate.snapshot()['events']) != len(self._account.snapshot()['events']) + 1:
            raise ValueError('new envelope aliases an existing business event')
        envelopes = self._envelopes + [deepcopy(envelope)]
        results = {**self._results, event_id: (sequence, deepcopy(result))}
        returned = deepcopy(result)
        self._account, self._envelopes, self._results = candidate, envelopes, results
        return returned

    def export_checkpoint(self) -> dict:
        return dict(format_version=1, header=deepcopy(self._header),
                    envelopes=deepcopy(self._envelopes), prefix_sha256=_digest(self._envelopes),
                    snapshot_sha256=_digest(self.snapshot()))

    @classmethod
    def restore(cls, checkpoint: dict) -> 'SyntheticReplay':
        _keys(checkpoint, ('format_version', 'header', 'envelopes', 'prefix_sha256', 'snapshot_sha256'))
        if type(checkpoint['format_version']) is not int or checkpoint['format_version'] != 1:
            raise ValueError('checkpoint format_version must be integer 1')
        header = checkpoint['header']
        _keys(header, ('symbol', 'initial_cash', 'rules'))
        rules = account.SyntheticRules(**_payload(header['rules'], _RULES))
        cash = _decimal(header['initial_cash'])
        if type(checkpoint['envelopes']) is not list:
            raise ValueError('checkpoint envelopes must be a list')
        for key in ('prefix_sha256', 'snapshot_sha256'):
            if type(checkpoint[key]) is not str or not re.fullmatch('[0-9a-f]{64}', checkpoint[key]):
                raise ValueError('checkpoint digests must be lowercase SHA256')
        if _digest(checkpoint['envelopes']) != checkpoint['prefix_sha256']:
            raise ValueError('checkpoint prefix digest mismatch')
        restored = cls(symbol=header['symbol'], initial_cash=cash, rules=rules)
        for sequence, envelope in enumerate(checkpoint['envelopes'], 1):
            _envelope(envelope)
            if envelope['sequence'] != sequence:
                raise ValueError('checkpoint must contain the contiguous prefix exactly once')
            restored.apply(envelope)
        if _digest(restored.snapshot()) != checkpoint['snapshot_sha256']:
            raise ValueError('checkpoint snapshot digest mismatch')
        return restored


def replay_events(*, symbol: str, initial_cash: Decimal, rules: account.SyntheticRules,
                  events: list) -> SyntheticReplay:
    if type(events) is not list:
        raise ValueError('events must be a list of envelopes, not a path or stream')
    replay = SyntheticReplay(symbol=symbol, initial_cash=initial_cash, rules=rules)
    for envelope in events:
        replay.apply(envelope)
    return replay
