"""Generated-event teaching ledger, not a broker, market-data adapter or sandbox.

Only fictional SYNTH.* assets are admitted. Labelling real inputs as synthetic is
not prevented against a malicious local caller. No returns/PnL are calculated.
Buy acceptance reserves an explicit total-cost budget; sells reserve unlocked lots.
Staged dividends require manual registration, recognition and payment events.
SyntheticAction cash_distribution is an explicitly legacy immediate-cash fixture.
Share rounding is account-level; signed cash compensation is paid by this account,
not a reproduction of any historical fund/manager's rounding or subsidy policy.
Rounding residuals inherit the latest sell lock; this can delay availability.
"""

from copy import deepcopy
from dataclasses import asdict, dataclass
from decimal import Decimal, DecimalException, Inexact, ROUND_CEILING, ROUND_FLOOR, localcontext
import re


def _integer(value, label, *, positive=False):
    if type(value) is not int or value < (1 if positive else 0):
        raise ValueError(f'{label} must be a strict {"positive" if positive else "nonnegative"} int')


def _amount(value, label, *, positive=False):
    if type(value) is not Decimal or not value.is_finite() or value < 0 or (positive and value == 0):
        raise ValueError(f'{label} must be a finite {"positive" if positive else "nonnegative"} Decimal')


def _identifier(value, label):
    if type(value) is not str or not value.strip():
        raise ValueError(f'{label} must be a nonempty string')


@dataclass(frozen=True)
class SyntheticRules:
    lot_size: int
    sell_delay_sessions: int
    allow_odd_lot_sell: bool

    def __post_init__(self):
        _integer(self.lot_size, 'lot_size', positive=True)
        _integer(self.sell_delay_sessions, 'sell_delay_sessions')
        if type(self.allow_odd_lot_sell) is not bool:
            raise ValueError('allow_odd_lot_sell must be bool')


@dataclass(frozen=True)
class SyntheticFees:
    commission_rate: Decimal
    min_commission: Decimal
    slippage_per_unit: Decimal

    def __post_init__(self):
        for key, value in asdict(self).items():
            _amount(value, key)


@dataclass(frozen=True)
class SyntheticDecision:
    order_id: str
    session: int
    side: str
    units: int

    def __post_init__(self):
        _identifier(self.order_id, 'order_id')
        _integer(self.session, 'session')
        _integer(self.units, 'units', positive=True)
        if self.side not in ('buy', 'sell'):
            raise ValueError('side must be buy or sell')


@dataclass(frozen=True)
class SyntheticFill:
    fill_id: str
    order_id: str
    session: int
    units: int
    unit_price: Decimal
    fees: SyntheticFees

    def __post_init__(self):
        _identifier(self.fill_id, 'fill_id')
        _identifier(self.order_id, 'order_id')
        _integer(self.session, 'session')
        _integer(self.units, 'units', positive=True)
        _amount(self.unit_price, 'unit_price', positive=True)
        if type(self.fees) is not SyntheticFees:
            raise ValueError('fees must be explicit SyntheticFees')
        self.fees.__post_init__()


@dataclass(frozen=True)
class SyntheticAction:
    event_id: str
    session: int
    kind: str
    unit_value_before: Decimal
    unit_value_after: Decimal
    rounding: str
    ratio: Decimal | None = None
    cash_per_unit: Decimal | None = None

    def __post_init__(self):
        _identifier(self.event_id, 'event_id')
        _integer(self.session, 'session')
        _amount(self.unit_value_before, 'unit_value_before', positive=True)
        _amount(self.unit_value_after, 'unit_value_after', positive=True)
        if self.kind not in ('cash_distribution', 'share_conversion', 'share_split'):
            raise ValueError('unknown synthetic corporate-action kind')
        if self.rounding not in ('exact', 'floor', 'ceil'):
            raise ValueError('rounding must be exact, floor or ceil')
        if self.kind == 'cash_distribution':
            if self.ratio is not None or self.rounding != 'exact':
                raise ValueError('cash_distribution requires exact rounding and no ratio')
            _amount(self.cash_per_unit, 'cash_per_unit', positive=True)
        else:
            _amount(self.ratio, 'ratio', positive=True)
            if self.cash_per_unit is not None:
                raise ValueError('share action must not contain cash_per_unit')


@dataclass(frozen=True)
class SyntheticDividend:
    dividend_id: str
    registration_session: int
    ex_session: int
    payment_session: int
    cash_per_unit: Decimal

    def __post_init__(self):
        _identifier(self.dividend_id, 'dividend_id')
        for name in ('registration_session', 'ex_session', 'payment_session'):
            _integer(getattr(self, name), name)
        if not self.registration_session < self.ex_session <= self.payment_session:
            raise ValueError('dividend sessions require registration < ex <= payment')
        _amount(self.cash_per_unit, 'cash_per_unit', positive=True)


class SyntheticAccount:
    def __init__(self, *, symbol: str, initial_cash: Decimal, rules: SyntheticRules):
        if type(symbol) is not str or not re.fullmatch(r'SYNTH\.[A-Z][A-Z0-9_]{0,31}', symbol):
            raise ValueError('only fictional SYNTH.* symbols are accepted')
        _amount(initial_cash, 'initial_cash')
        if type(rules) is not SyntheticRules:
            raise ValueError('rules must be explicit SyntheticRules')
        rules.__post_init__()
        self._initial_cash = initial_cash
        self._rules = rules
        self._state = dict(symbol=symbol, initial_cash=initial_cash, rules=asdict(rules),
                           cash=initial_cash, units=0, session=-1, lots=[], orders={},
                           journal=[], events=[], fills={}, actions={}, dividends={},
                           cash_reserved=Decimal(0), available_cash=initial_cash,
                           units_reserved=0, available_units=0, receivables=Decimal(0))

    def snapshot(self) -> dict:
        return deepcopy(self._state)

    def _prepare(self, session):
        _integer(session, 'session')
        if session < self._state['session']:
            raise ValueError('session must not move backwards')
        # shortcut: copy-on-event in-memory ledger; replace only for separately authorized scale.
        state = deepcopy(self._state)
        state['session'] = session
        return state

    @staticmethod
    def _reserved_lots(state):
        reserved = {}
        for order in state['orders'].values():
            for lot_id, units in order['reserved_lots'].items():
                reserved[lot_id] = reserved.get(lot_id, 0) + units
        return reserved

    @staticmethod
    def _cash_reserved(state):
        return sum((o['cash_reserved'] for o in state['orders'].values()), Decimal(0))

    def _commit(self, state, result):
        try:
            with localcontext() as ctx:
                ctx.traps[Inexact] = True
                reserved = self._reserved_lots(state)
                lots = {lot['lot_id']: lot for lot in state['lots']}
                for lot_id, units in reserved.items():
                    if (units <= 0 or lot_id not in lots or units > lots[lot_id]['units']
                            or lots[lot_id]['unlock_session'] > state['session']):
                        raise ValueError('synthetic lot reservation identity failed')
                for order in state['orders'].values():
                    active = order['status'] in ('accepted', 'partially_filled')
                    if order['cash_reserved'] < 0 or (not active and (
                            order['cash_reserved'] or order['reserved_lots'])):
                        raise ValueError('synthetic reservation lifecycle failed')
                    if order['side'] == 'sell':
                        if order['cash_reserved'] or (active and
                                sum(order['reserved_lots'].values()) != order['remaining_units']):
                            raise ValueError('synthetic sell reservation identity failed')
                    elif order['reserved_lots']:
                        raise ValueError('buy cannot reserve units')
                    elif order['cash_limit'] is not None:
                        spent = -sum((j['cash_delta'] for j in state['journal']
                            if j['kind'] == 'fill' and j['order_id'] == order['order_id']), Decimal(0))
                        if spent > order['cash_limit'] or (active and
                                order['cash_reserved'] != order['cash_limit'] - spent):
                            raise ValueError('synthetic total-cost budget identity failed')
                state['cash_reserved'] = self._cash_reserved(state)
                state['available_cash'] = state['cash'] - state['cash_reserved']
                state['units_reserved'] = sum(reserved.values())
                state['available_units'] = sum(lot['units'] for lot in state['lots']
                    if lot['unlock_session'] <= state['session']) - state['units_reserved']
                expected_receivables = sum((d['amount'] for d in state['dividends'].values()
                    if d['status'] == 'recognized'), Decimal(0))
                if (state['cash'] < 0 or state['units'] < 0 or state['available_cash'] < 0
                        or state['available_units'] < 0 or state['receivables'] < 0
                        or state['cash'] != self._initial_cash + sum(
                            (j['cash_delta'] for j in state['journal']), Decimal(0))
                        or state['units'] != sum(j['units_delta'] for j in state['journal'])
                        or state['units'] != sum(lot['units'] for lot in state['lots'])
                        or state['receivables'] != expected_receivables
                        or state['receivables'] != sum(
                            (j['receivables_delta'] for j in state['journal']), Decimal(0))):
                    raise ValueError('synthetic journal identity failed')
        except DecimalException as exc:
            raise ValueError('Decimal precision insufficient; no state changed') from exc
        returned = deepcopy(result)
        self._state = state
        return returned

    def _lot_check(self, side, units):
        if units % self._rules.lot_size and (side == 'buy' or not self._rules.allow_odd_lot_sell):
            raise ValueError('units violate explicit lot rules')

    @staticmethod
    def _order(state, order_id):
        _identifier(order_id, 'order_id')
        if order_id not in state['orders']:
            raise ValueError('unknown order_id')
        return state['orders'][order_id]

    def create_order(self, decision: SyntheticDecision) -> dict:
        if type(decision) is not SyntheticDecision:
            raise ValueError('expected a generated SyntheticDecision, not data rows or paths')
        decision.__post_init__()
        state = self._prepare(decision.session)
        if decision.order_id in state['orders']:
            raise ValueError('duplicate order_id')
        self._lot_check(decision.side, decision.units)
        order = dict(order_id=decision.order_id, decision_session=decision.session,
                     side=decision.side, units=decision.units, filled_units=0,
                     remaining_units=decision.units, status='created', reason=None,
                     cash_limit=None, cash_reserved=Decimal(0), reserved_lots={})
        state['orders'][decision.order_id] = order
        state['events'].append(dict(kind='created', session=decision.session, decision=asdict(decision)))
        return self._commit(state, order)

    def _transition(self, order_id, session, status, reason=None):
        state = self._prepare(session)
        order = self._order(state, order_id)
        allowed = ('created', 'accepted', 'partially_filled') if status == 'cancelled' else ('created', 'accepted')
        if order['status'] not in allowed:
            raise ValueError('invalid order state transition')
        if reason is not None:
            _identifier(reason, 'reason')
        order.update(status=status, reason=reason, cash_reserved=Decimal(0), reserved_lots={})
        state['events'].append(dict(kind=status, session=session, order_id=order_id, reason=reason))
        return self._commit(state, order)

    def accept_order(self, order_id: str, session: int, *, cash_limit: Decimal | None = None) -> dict:
        state = self._prepare(session)
        order = self._order(state, order_id)
        if order['status'] != 'created':
            raise ValueError('only created orders can be accepted')
        try:
            with localcontext() as ctx:
                ctx.traps[Inexact] = True
                if order['side'] == 'buy':
                    _amount(cash_limit, 'cash_limit', positive=True)
                    if cash_limit > state['cash'] - self._cash_reserved(state):
                        raise ValueError('insufficient unreserved cash for total-cost budget')
                    order.update(cash_limit=cash_limit, cash_reserved=cash_limit)
                else:
                    if cash_limit is not None:
                        raise ValueError('sell orders do not accept cash_limit')
                    reserved = self._reserved_lots(state)
                    remaining = order['remaining_units']
                    for lot in state['lots']:
                        if lot['unlock_session'] <= session:
                            units = min(remaining, lot['units'] - reserved.get(lot['lot_id'], 0))
                            if units:
                                order['reserved_lots'][lot['lot_id']] = units
                                remaining -= units
                    if remaining:
                        raise ValueError('insufficient unreserved unlocked units at acceptance')
                order['status'] = 'accepted'
        except DecimalException as exc:
            raise ValueError('Decimal precision insufficient; no state changed') from exc
        state['events'].append(dict(kind='accepted', session=session, order_id=order_id, cash_limit=cash_limit))
        return self._commit(state, order)

    def reject_order(self, order_id: str, session: int, reason: str) -> dict:
        _identifier(reason, 'reason')
        return self._transition(order_id, session, 'rejected', reason)

    def cancel_order(self, order_id: str, session: int) -> dict:
        return self._transition(order_id, session, 'cancelled')

    @staticmethod
    def _replay(records, identity, event):
        if identity not in records:
            return None
        if records[identity]['event'] != asdict(event):
            raise ValueError('event ID conflicts with prior content')
        return deepcopy(records[identity]['result'])

    @staticmethod
    def _journal(state, record):
        entry = dict(record)
        entry.setdefault('receivables_delta', Decimal(0))
        entry.update(cash_balance=state['cash'], units_balance=state['units'],
                     receivables_balance=state['receivables'])
        state['journal'].append(entry)

    def fill(self, event: SyntheticFill) -> dict:
        if type(event) is not SyntheticFill:
            raise ValueError('expected a generated SyntheticFill')
        event.__post_init__()
        replay = self._replay(self._state['fills'], event.fill_id, event)
        if replay is not None:
            return replay
        state = self._prepare(event.session)
        order = self._order(state, event.order_id)
        if order['status'] not in ('accepted', 'partially_filled'):
            raise ValueError('only accepted orders can fill')
        if event.session <= order['decision_session']:
            raise ValueError('fill must be in a later session than its decision')
        if event.units > order['remaining_units']:
            raise ValueError('fill exceeds remaining units')
        self._lot_check(order['side'], event.units)
        try:
            with localcontext() as ctx:
                ctx.traps[Inexact] = True
                execution_price = event.unit_price + (event.fees.slippage_per_unit
                    if order['side'] == 'buy' else -event.fees.slippage_per_unit)
                if execution_price <= 0:
                    raise ValueError('slippage leaves a nonpositive execution price')
                gross = execution_price * event.units
                commission = max(event.fees.min_commission, gross * event.fees.commission_rate)
                cash_delta = -gross - commission if order['side'] == 'buy' else gross - commission
                if order['side'] == 'buy':
                    if -cash_delta > order['cash_reserved']:
                        raise ValueError('fill total cost exceeds own remaining cash_limit budget')
                    order['cash_reserved'] += cash_delta
                    units_delta = event.units
                    state['lots'].append(dict(lot_id=event.fill_id, units=event.units,
                        unlock_session=event.session + self._rules.sell_delay_sessions))
                else:
                    if state['cash'] - self._cash_reserved(state) + cash_delta < 0:
                        raise ValueError('sell costs exceed unreserved cash and sale proceeds')
                    units_delta = -event.units
                    remaining = event.units
                    for lot in state['lots']:
                        sold = min(order['reserved_lots'].get(lot['lot_id'], 0), remaining)
                        if sold:
                            lot['units'] -= sold
                            order['reserved_lots'][lot['lot_id']] -= sold
                            remaining -= sold
                    if remaining:
                        raise ValueError('fill exceeds own reserved units')
                    order['reserved_lots'] = {k: v for k, v in order['reserved_lots'].items() if v}
                    state['lots'] = [lot for lot in state['lots'] if lot['units']]
                state['cash'] += cash_delta
                state['units'] += units_delta
                order['filled_units'] += event.units
                order['remaining_units'] -= event.units
                order['status'] = 'filled' if not order['remaining_units'] else 'partially_filled'
                if order['status'] == 'filled':
                    order['cash_reserved'] = Decimal(0)
                    order['reserved_lots'] = {}
                record = dict(kind='fill', session=event.session, fill_id=event.fill_id,
                    order_id=event.order_id, side=order['side'], units=event.units,
                    reference_unit_price=event.unit_price, execution_unit_price=execution_price,
                    fees=asdict(event.fees), gross=gross, commission=commission,
                    cash_delta=cash_delta, units_delta=units_delta)
        except DecimalException as exc:
            raise ValueError('Decimal precision insufficient; no state changed') from exc
        self._journal(state, record)
        state['events'].append(deepcopy(record))
        state['fills'][event.fill_id] = dict(event=asdict(event), result=deepcopy(order))
        return self._commit(state, order)

    def apply_action(self, event: SyntheticAction) -> dict:
        if type(event) is not SyntheticAction:
            raise ValueError('expected a generated SyntheticAction')
        event.__post_init__()
        replay = self._replay(self._state['actions'], event.event_id, event)
        if replay is not None:
            return replay
        state = self._prepare(event.session)
        if event.event_id in state['dividends']:
            raise ValueError('event ID already belongs to a staged dividend')
        if any(o['status'] in ('created', 'accepted', 'partially_filled') for o in state['orders'].values()):
            raise ValueError('cancel unfinished orders before a corporate action')
        if event.kind != 'cash_distribution' and any(
                d['status'] != 'paid' for d in state['dividends'].values()):
            raise ValueError('pending staged dividends block share conversions and splits')
        old_units = state['units']
        try:
            with localcontext() as ctx:
                ctx.traps[Inexact] = True
                if event.kind == 'cash_distribution':
                    if event.unit_value_before != event.unit_value_after + event.cash_per_unit:
                        raise ValueError('cash distribution does not conserve synthetic per-unit value')
                    new_units = old_units
                    cash_delta = old_units * event.cash_per_unit
                else:
                    if event.unit_value_before != event.ratio * event.unit_value_after:
                        raise ValueError('ratio and synthetic before/after values are inconsistent')
                    exact_units = old_units * event.ratio
                    rounded = exact_units.to_integral_value(rounding=(
                        ROUND_CEILING if event.rounding == 'ceil' else ROUND_FLOOR))
                    if event.rounding == 'exact' and exact_units != rounded:
                        raise ValueError('exact rounding requires integral account units')
                    new_units = int(rounded)
                    cash_delta = old_units * event.unit_value_before - new_units * event.unit_value_after
                    if state['cash'] + cash_delta < 0:
                        raise ValueError('insufficient cash for signed rounding compensation')
                    if state['lots']:
                        for lot in state['lots']:
                            lot['units'] = int((lot['units'] * event.ratio).to_integral_value(rounding=ROUND_FLOOR))
                        # Residual units inherit the latest lock, never an earlier sell date.
                        latest = max(state['lots'], key=lambda lot: lot['unlock_session'])
                        latest['units'] += new_units - sum(lot['units'] for lot in state['lots'])
                        state['lots'] = [lot for lot in state['lots'] if lot['units']]
                value_before = state['cash'] + old_units * event.unit_value_before
                state['cash'] += cash_delta
                state['units'] = new_units
                value_after = state['cash'] + new_units * event.unit_value_after
                if value_before != value_after:
                    raise ValueError('synthetic corporate-action value identity failed')
                record = dict(kind=event.kind, session=event.session, event_id=event.event_id,
                    parameters=asdict(event), old_units=old_units, new_units=new_units,
                    cash_delta=cash_delta, units_delta=new_units - old_units,
                    synthetic_value_before=value_before, synthetic_value_after=value_after,
                    rounding_cash_adjustment=cash_delta if event.kind != 'cash_distribution' else Decimal(0))
        except DecimalException as exc:
            raise ValueError('Decimal precision insufficient; no state changed') from exc
        self._journal(state, record)
        state['events'].append(deepcopy(record))
        state['actions'][event.event_id] = dict(event=asdict(event), result=deepcopy(record))
        return self._commit(state, record)

    def register_dividend(self, event: SyntheticDividend) -> dict:
        if type(event) is not SyntheticDividend:
            raise ValueError('expected a generated SyntheticDividend')
        event.__post_init__()
        if event.dividend_id in self._state['actions']:
            raise ValueError('dividend ID already belongs to an immediate corporate action')
        previous = self._state['dividends'].get(event.dividend_id)
        if previous is not None:
            if previous['event'] != asdict(event):
                raise ValueError('dividend ID conflicts with prior content')
            return deepcopy(previous['stages']['registration']['result'])
        state = self._prepare(event.registration_session)
        try:
            with localcontext() as ctx:
                ctx.traps[Inexact] = True
                amount = state['units'] * event.cash_per_unit
        except DecimalException as exc:
            raise ValueError('Decimal precision insufficient; no state changed') from exc
        record = dict(kind='dividend_registration', session=event.registration_session,
            dividend_id=event.dividend_id, event=asdict(event), registered_units=state['units'],
            amount=amount, cash_delta=Decimal(0), units_delta=0, receivables_delta=Decimal(0))
        self._journal(state, record)
        result = state['journal'][-1]
        state['dividends'][event.dividend_id] = dict(event=asdict(event), status='registered',
            registered_units=state['units'], amount=amount, stages={
                'registration': dict(session=event.registration_session, result=deepcopy(result))})
        state['events'].append(deepcopy(record))
        return self._commit(state, result)

    def _settle_dividend(self, dividend_id, session, stage):
        _identifier(dividend_id, 'dividend_id')
        _integer(session, 'session')
        previous = self._state['dividends'].get(dividend_id)
        if previous is None:
            raise ValueError('unknown dividend_id; registration is required')
        if stage in previous['stages']:
            if session != previous['stages'][stage]['session']:
                raise ValueError('dividend stage replay conflicts with prior session')
            return deepcopy(previous['stages'][stage]['result'])
        state = self._prepare(session)
        dividend = state['dividends'][dividend_id]
        if stage == 'recognition':
            if dividend['status'] != 'registered' or session != dividend['event']['ex_session']:
                raise ValueError('recognition requires registered dividend at its exact ex session')
            cash_delta, receivables_delta, status = Decimal(0), dividend['amount'], 'recognized'
        else:
            if dividend['status'] != 'recognized' or session < dividend['event']['payment_session']:
                raise ValueError('payment requires recognition and session >= scheduled payment')
            cash_delta, receivables_delta, status = dividend['amount'], dividend['amount'].copy_negate(), 'paid'
        try:
            with localcontext() as ctx:
                ctx.traps[Inexact] = True
                state['cash'] += cash_delta
                state['receivables'] += receivables_delta
        except DecimalException as exc:
            raise ValueError('Decimal precision insufficient; no state changed') from exc
        dividend['status'] = status
        record = dict(kind='dividend_' + stage, session=session, dividend_id=dividend_id,
            registered_units=dividend['registered_units'], amount=dividend['amount'],
            cash_delta=cash_delta, units_delta=0, receivables_delta=receivables_delta)
        self._journal(state, record)
        result = state['journal'][-1]
        dividend['stages'][stage] = dict(session=session, result=deepcopy(result))
        state['events'].append(deepcopy(record))
        return self._commit(state, result)

    def recognize_dividend(self, dividend_id: str, session: int) -> dict:
        return self._settle_dividend(dividend_id, session, 'recognition')

    def pay_dividend(self, dividend_id: str, session: int) -> dict:
        return self._settle_dividend(dividend_id, session, 'payment')
