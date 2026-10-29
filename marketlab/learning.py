"""Local dataset inspection and synthetic-only strategy teaching, not execution."""
from datetime import date, timedelta

from .data import load_snapshot, validate_bars


def inspect_dataset(snapshot, *, consent_path):
    """Validate an authorised BaoStock snapshot; return metadata, never price rows."""
    bars, manifest = load_snapshot(snapshot, consent_path=consent_path)
    if manifest['provider'] != 'baostock' or manifest['symbol'] not in {'sh.510300', 'sh.510500'}:
        raise ValueError('learning entry requires the authorised BaoStock ETF snapshots')
    return {
        'mode': 'LEARNING_ONLY', 'symbol': manifest['symbol'], 'rows': len(bars),
        'first_date': manifest['first_date'], 'last_date': manifest['last_date'],
        'bars_sha256': manifest['bars_sha256'], 'adjustment': manifest['adjustment'],
        'warmup_rows_sufficient': len(bars) >= 21,
        'strategy_example': 'previous-20-close entry / previous-10-low exit',
        'real_strategy_evaluation_performed': False, 'backtest_enabled': False,
        'broker_connected': False, 'external_model_upload': False,
        'limitations': manifest.get('limitations', []) + [
            'Warmup sufficiency is not data or strategy eligibility.',
            'Raw ETF prices include distributions and the 510500 2022 split; no automatic price correction.',
            'This command only loads and validates data; it does not evaluate strategy on real bars.',
        ],
    }


def training_decision(history, *, holding=False, pending=False):
    """One synthetic teaching decision at close; caller supplies only history so far.

    This is an educational fragment of the existing ETF baseline, not either
    original system. No fills, account state, holding-time exit or performance.
    """
    if type(holding) is not bool or type(pending) is not bool:
        raise ValueError('holding and pending must be bool')
    validate_bars(history)
    if pending:
        return 'PENDING_EXAMPLE'
    if len(history) < 21:
        return 'WARMUP'
    prior, current = history[:-1], history[-1]
    if holding:
        return 'EXIT_EXAMPLE' if current['close'] < min(row['low'] for row in prior[-10:]) else 'HOLD_EXAMPLE'
    return 'ENTRY_EXAMPLE' if current['close'] > max(row['close'] for row in prior[-20:]) else 'WAIT_EXAMPLE'


def synthetic_demo():
    """Run generated fixtures only; there is deliberately no real-data strategy CLI."""
    start = date(2021, 1, 4)
    bars = [dict(date=(start + timedelta(days=i + 2 * (i // 5))).isoformat(),
                 open=10.0, high=11.0, low=9.0, close=10.0, volume=100.0)
            for i in range(21)]
    entry = [*bars[:-1], dict(bars[-1], open=11.0, high=12.0, low=10.0, close=11.0)]
    exit_rows = [*bars[:-1], dict(bars[-1], open=8.0, high=9.0, low=7.0, close=8.0)]
    return {'mode': 'SYNTHETIC_ONLY', 'warmup': training_decision(bars[:20]),
            'entry_example': training_decision(entry),
            'holding_example': training_decision(bars, holding=True),
            'exit_example': training_decision(exit_rows, holding=True),
            'execution_timing': 'decision at close; any future fill would require next-session data',
            'fills_simulated': 0, 'performance_computed': False, 'network_calls': 0}


def synthetic_account_demo():
    """Exercise generic events on invented values; never evaluate a price strategy."""
    import json
    from decimal import Decimal
    from .synthetic_account import (SyntheticAccount, SyntheticAction, SyntheticDecision,
                                    SyntheticFees, SyntheticFill, SyntheticRules)

    number = Decimal
    account = SyntheticAccount(symbol='SYNTH.ETF', initial_cash=number('1000'),
                               rules=SyntheticRules(lot_size=2, sell_delay_sessions=1,
                                                    allow_odd_lot_sell=True))
    fees = SyntheticFees(commission_rate=number('0.01'), min_commission=number('0.10'),
                         slippage_per_unit=number('0.05'))
    account.create_order(SyntheticDecision('buy', 0, 'buy', 10))
    account.accept_order('buy', 0, cash_limit=number('110'))
    first = SyntheticFill('buy-part-1', 'buy', 1, 4, number('10'), fees)
    account.fill(first)
    before_replay = account.snapshot()
    account.fill(first)
    assert account.snapshot() == before_replay
    account.fill(SyntheticFill('buy-part-2', 'buy', 2, 6, number('10'), fees))

    account.create_order(SyntheticDecision('cancel-example', 2, 'buy', 2))
    account.accept_order('cancel-example', 2, cash_limit=number('25'))
    account.cancel_order('cancel-example', 2)
    account.create_order(SyntheticDecision('reject-example', 2, 'buy', 2))
    account.reject_order('reject-example', 2, 'invented risk veto, not a market rule')

    actions = [
        SyntheticAction('dividend', 3, 'cash_distribution', number('10'), number('9'),
                        'exact', cash_per_unit=number('1')),
        SyntheticAction('conversion', 4, 'share_conversion', number('9'), number('12'),
                        'floor', ratio=number('0.75')),
        SyntheticAction('split', 5, 'share_split', number('12'), number('8'),
                        'ceil', ratio=number('1.5')),
    ]
    conservation = []
    for event in actions:
        before = account.snapshot()
        account.apply_action(event)
        after = account.snapshot()
        value_before = before['cash'] + before['units'] * event.unit_value_before
        value_after = after['cash'] + after['units'] * event.unit_value_after
        assert value_before == value_after
        conservation.append({'event_id': event.event_id, 'kind': event.kind,
                             'units_before': before['units'], 'units_after': after['units'],
                             'cash_delta': after['cash'] - before['cash'],
                             'economic_value_before': value_before, 'economic_value_after': value_after})

    account.create_order(SyntheticDecision('close', 5, 'sell', 11))
    account.accept_order('close', 5)
    account.fill(SyntheticFill('close-fill', 'close', 6, 11, number('8'), fees))
    final = account.snapshot()
    cash_rebuilt = number('1000') + sum((entry['cash_delta'] for entry in final['journal']), number('0'))
    units_rebuilt = sum(entry['units_delta'] for entry in final['journal'])
    assert cash_rebuilt == final['cash'] and units_rebuilt == final['units'] == 0
    result = {'mode': 'SYNTHETIC_ONLY', 'strategy_agnostic': True,
              'training_decision_called': False, 'real_data_loaded': False,
              'network_calls': 0, 'performance_computed': False,
              'initial_cash': number('1000'), 'synthetic_fees': {
                  'commission_rate': fees.commission_rate, 'min_commission': fees.min_commission,
                  'slippage_per_unit': fees.slippage_per_unit},
              'fill_replay_unchanged': True, 'corporate_action_conservation': conservation,
              'cash_rebuilt': cash_rebuilt, 'units_rebuilt': units_rebuilt, 'final': final,
              'limitations': ['Invented fees and constraints, not broker or ETF rules.',
                              'Immediate dividend only; no entitlement/receivable/payment separation.',
                              'Rounding uses holder cash compensation, not 2015/2022 historical fund policy.',
                              'Total cash caps and unlocked-lot reservations; no broker settlement or strategy performance.']}

    def decimal_json(value):
        if isinstance(value, Decimal):
            return str(value)
        raise TypeError('unexpected non-JSON synthetic account output')

    return json.loads(json.dumps(result, default=decimal_json))


def synthetic_causal_fixture():
    """Run one fixed teaching candidate against a no-trade baseline on invented bars."""
    import json
    from decimal import Decimal
    from .synthetic_account import (SyntheticAccount, SyntheticDecision, SyntheticFees,
                                    SyntheticFill, SyntheticRules)

    # A fixed, deliberately tiny path: entry signal at close 20, next-open fill,
    # exit signal at close 22, next-open fill. No caller-supplied data is admitted.
    dates = []
    current = date(2030, 1, 1)
    while len(dates) < 24:
        if current.weekday() < 5:
            dates.append(current.isoformat())
        current += timedelta(days=1)
    bars = [dict(date=day, open=10.0, high=12.0, low=9.0, close=10.0, volume=100.0)
            for day in dates]
    bars[20]['close'] = 11.0
    bars[21]['open'] = 12.0
    bars[22].update(low=7.0, close=8.0)
    bars[23].update(open=7.0, low=6.0)

    rules = SyntheticRules(lot_size=1, sell_delay_sessions=1, allow_odd_lot_sell=True)
    candidate = SyntheticAccount(symbol='SYNTH.CANDIDATE', initial_cash=Decimal('100'), rules=rules)
    baseline = SyntheticAccount(symbol='SYNTH.NO_TRADE', initial_cash=Decimal('100'), rules=rules)
    zero = Decimal('0')
    fees = SyntheticFees(zero, zero, zero)
    pending = None
    decisions = []
    fills = []

    for session, bar in enumerate(bars):
        if pending is not None:
            side, order_id = pending
            candidate.fill(SyntheticFill(f'fill-{order_id}', order_id, session, 1,
                                         Decimal(str(bar['open'])), fees))
            fills.append(dict(order_id=order_id, session=session, side=side,
                              reference_open=str(bar['open'])))
            pending = None
        if session == 0:
            continue
        decision = training_decision(bars[:session + 1], holding=candidate.snapshot()['units'] > 0,
                                     pending=pending is not None)
        if decision in ('ENTRY_EXAMPLE', 'EXIT_EXAMPLE'):
            side = 'buy' if decision == 'ENTRY_EXAMPLE' else 'sell'
            order_id = f'{side}-{session}'
            candidate.create_order(SyntheticDecision(order_id, session, side, 1))
            candidate.accept_order(order_id, session,
                                   cash_limit=Decimal('20') if side == 'buy' else None)
            pending = (side, order_id)
            decisions.append(dict(session=session, decision=decision, order_id=order_id))

    if pending is not None:
        raise AssertionError('fixture ended with an unfilled order')
    for account in (candidate, baseline):
        for journal_entry in account.snapshot()['journal']:
            if journal_entry['kind'] != 'fill':
                raise AssertionError('fixture journal contains a non-fill economic event')
    result = {
        'mode': 'SYNTHETIC_ONLY', 'real_data_loaded': False, 'network_calls': 0,
        'performance_computed': False, 'parameter_search_performed': False,
        'candidate': {'decisions': decisions, 'fills': fills, 'final': candidate.snapshot()},
        'no_trade_baseline': {'decisions': [], 'fills': [], 'final': baseline.snapshot(),
                              'clock_scope': 'untouched_initial_state_not_session_23'},
        'limitations': ['One generated path and one fixed educational rule; no strategy comparison.',
                        'Invented opens, fees and account constraints; not market or broker rules.',
                        'Synthetic accounting behavior does not establish real-market effectiveness.'],
    }

    def decimal_json(value):
        if isinstance(value, Decimal):
            return str(value)
        raise TypeError('unexpected non-JSON synthetic fixture output')

    return json.loads(json.dumps(result, default=decimal_json))


def synthetic_settlement_demo():
    """Generate bounded reservations, staged rights and replay; never load market rows."""
    import json
    from decimal import Decimal
    from .synthetic_account import SyntheticRules
    from .synthetic_replay import SyntheticReplay, replay_events

    header = dict(symbol='SYNTH.SETTLEMENT', initial_cash=Decimal('100'),
                  rules=SyntheticRules(1, 1, True))
    engine = SyntheticReplay(**header)
    restored = None
    events, trace, rejected = [], [], []
    zero_fees = dict(commission_rate='0', min_commission='0', slippage_per_unit='0')

    def command(kind, payload):
        event = dict(version=1, sequence=len(events) + 1,
                     event_id=f'generated-{len(events) + 1}', kind=kind, payload=payload)
        engine.apply(event)
        if restored is not None:
            restored.apply(event)
            assert restored.snapshot() == engine.snapshot()
        events.append(event)
        state = engine.snapshot()
        trace.append(dict(kind=kind, cash=state['cash'], reserved=state['cash_reserved'],
                          available=state['available_cash'], units=state['units'],
                          units_reserved=state['units_reserved'], receivables=state['receivables']))
        return event

    def refused(identity, kind, payload):
        event = dict(version=1, sequence=len(events) + 1, event_id=identity, kind=kind, payload=payload)
        for target in [engine] + ([restored] if restored is not None else []):
            before = target.export_checkpoint()
            try:
                target.apply(event)
            except ValueError:
                pass
            else:
                raise AssertionError('synthetic boundary was not enforced')
            assert target.export_checkpoint() == before
        rejected.append(identity)

    def create(identity, session, side, units):
        return command('create_order', dict(order_id=identity, session=session, side=side, units=units))

    def accept(identity, session, cap=None):
        return command('accept_order', dict(order_id=identity, session=session, cash_limit=cap))

    def fill(identity, order, session, units, price):
        return command('fill', dict(fill_id=identity, order_id=order, session=session,
                                   units=units, unit_price=price, fees=dict(zero_fees)))

    for identity in ('buy-a', 'buy-b'):
        create(identity, 0, 'buy', 4)
        accept(identity, 0, '45')
    assert engine.snapshot()['available_cash'] == Decimal('10')
    create('blocked-cash', 0, 'buy', 1)
    refused('cash-already-promised', 'accept_order',
            dict(order_id='blocked-cash', session=0, cash_limit='11'))
    command('reject_order', dict(order_id='blocked-cash', session=0, reason='invented cap test'))
    partial = fill('partial-a', 'buy-a', 1, 2, '10')
    before = engine.export_checkpoint()
    engine.apply(partial)
    assert engine.export_checkpoint() == before
    command('cancel_order', dict(order_id='buy-a', session=1))
    assert engine.snapshot()['available_cash'] == Decimal('35')
    fill('full-b', 'buy-b', 2, 4, '10')
    command('register_dividend', dict(dividend_id='cash-right', registration_session=2,
                                     ex_session=4, payment_session=6, cash_per_unit='1'))
    checkpoint = json.loads(json.dumps(engine.export_checkpoint()))
    restored = SyntheticReplay.restore(checkpoint)
    assert restored.snapshot() == engine.snapshot()

    create('sell-early', 2, 'sell', 2)
    accept('sell-early', 2)
    fill('early-sale', 'sell-early', 3, 2, '9')
    create('post-record-buy', 3, 'buy', 1)
    accept('post-record-buy', 3, '10')
    fill('late-buy', 'post-record-buy', 4, 1, '9')
    cash_before_ex = engine.snapshot()['cash']
    command('recognize_dividend', dict(dividend_id='cash-right', session=4))
    assert engine.snapshot()['cash'] == cash_before_ex == Decimal('49')
    assert engine.snapshot()['receivables'] == Decimal('6')
    create('cannot-spend-receivable', 4, 'buy', 1)
    refused('receivable-is-not-cash', 'accept_order',
            dict(order_id='cannot-spend-receivable', session=4, cash_limit='50'))
    command('reject_order', dict(order_id='cannot-spend-receivable', session=4,
                                 reason='receivable excluded from available cash'))
    refused('payment-too-early', 'pay_dividend', dict(dividend_id='cash-right', session=5))
    create('sell-rest', 4, 'sell', 5)
    accept('sell-rest', 5)
    fill('final-sale', 'sell-rest', 5, 5, '9')
    command('pay_dividend', dict(dividend_id='cash-right', session=7))
    final = engine.snapshot()
    full = replay_events(**header, events=events)
    assert full.snapshot() == restored.snapshot() == final
    assert final['cash'] == Decimal('100') and final['units'] == final['receivables'] == 0
    assert final['cash_reserved'] == final['units_reserved'] == 0
    result = dict(mode='SYNTHETIC_ONLY', strategy_agnostic=True, real_data_loaded=False,
                  network_calls=0, performance_computed=False, training_decision_called=False,
                  events_processed=len(events), checkpoint_prefix_events=len(checkpoint['envelopes']),
                  checkpoint_restored_equal=True, full_replay_equal=True, duplicate_event_noop=True,
                  failed_events_atomic=rejected, trace=trace, final=final,
                  limitations=['Generated total caps and zero fees, not broker parameters.',
                               'Synthetic integer sessions, not an exchange calendar.',
                               'Checkpoint hashes detect corruption, not malicious authorized rewriting.',
                               'Memory/JSON replay, no automatic file persistence or concurrent transactions.',
                               'No strategy optimization, real prices, returns or investment conclusion.'])
    def decimal_json(value):
        if isinstance(value, Decimal):
            return str(value)
        raise TypeError('non-JSON synthetic output')

    return json.loads(json.dumps(result, default=decimal_json))
