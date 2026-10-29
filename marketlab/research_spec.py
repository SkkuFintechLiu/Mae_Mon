"""One declarative, synthetic-only causality check; supplied Python is never run."""

import json
from datetime import date, timedelta
from decimal import Decimal

from .learning import training_decision
from .synthetic_account import (SyntheticAccount, SyntheticDecision, SyntheticFees,
                                SyntheticFill, SyntheticRules)


_REQUIRED = {'version', 'experiment', 'future_close'}


def validate_research_spec(spec):
    """Accept only the v1 future_path_invariance JSON object (or its dict form)."""
    if type(spec) is str:
        def unique_pairs(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError('duplicate spec key')
                result[key] = value
            return result

        try:
            spec = json.loads(spec, object_pairs_hook=unique_pairs)
        except (TypeError, json.JSONDecodeError) as exc:
            raise ValueError('invalid spec JSON') from exc
    if type(spec) is not dict or spec.keys() != _REQUIRED:
        raise ValueError('spec requires exactly version, experiment, future_close')
    if type(spec['version']) is not int or spec['version'] != 1:
        raise ValueError('unsupported spec version')
    if type(spec['experiment']) is not str or spec['experiment'] != 'future_path_invariance':
        raise ValueError('unsupported experiment')
    if type(spec['future_close']) is not int or spec['future_close'] not in (9, 10):
        raise ValueError('future_close must be integer 9 or 10')
    return {key: spec[key] for key in ('version', 'experiment', 'future_close')}


def _generated_bars():
    days = []
    current = date(2030, 1, 1)
    while len(days) < 24:
        if current.weekday() < 5:
            days.append(current.isoformat())
        current += timedelta(days=1)
    bars = [dict(date=day, open=10.0, high=12.0, low=9.0, close=10.0, volume=100.0)
            for day in days]
    bars[20]['close'] = 11.0
    bars[21]['open'] = 12.0
    bars[22].update(low=7.0, close=8.0)
    bars[23].update(open=7.0, low=6.0)
    return bars


def _trace(bars):
    account = SyntheticAccount(symbol='SYNTH.CANDIDATE', initial_cash=Decimal('100'),
                               rules=SyntheticRules(1, 1, True))
    fees = SyntheticFees(Decimal('0'), Decimal('0'), Decimal('0'))
    decisions, pending = [], None
    prefix = None
    for session, bar in enumerate(bars):
        if pending is not None:
            side, order_id = pending
            account.fill(SyntheticFill(f'fill-{order_id}', order_id, session, 1,
                                       Decimal(str(bar['open'])), fees))
            pending = None
        if session:
            decision = training_decision(bars[:session + 1], holding=account.snapshot()['units'] > 0,
                                         pending=pending is not None)
            if decision in ('ENTRY_EXAMPLE', 'EXIT_EXAMPLE'):
                side = 'buy' if decision == 'ENTRY_EXAMPLE' else 'sell'
                order_id = f'{side}-{session}'
                account.create_order(SyntheticDecision(order_id, session, side, 1))
                account.accept_order(order_id, session,
                                     cash_limit=Decimal('20') if side == 'buy' else None)
                pending = (side, order_id)
                decisions.append((session, decision, order_id))
        if session == 21:
            prefix = (decisions[:], account.snapshot()['events'])
    if pending is not None:
        raise AssertionError('synthetic path ended with an unfilled order')
    return prefix, decisions, account.snapshot()['events']


def run_research_spec(spec):
    """Validate a narrow input, render review text, and independently check fresh synthetic paths."""
    spec = validate_research_spec(spec)
    original = _generated_bars()
    changed = _generated_bars()
    changed[22]['close'] = float(spec['future_close'])
    first_prefix, first_decisions, first_events = _trace(original)
    other_prefix, other_decisions, other_events = _trace(changed)
    decisions_equal = first_prefix[0] == other_prefix[0]
    events_equal = first_prefix[1] == other_prefix[1]
    future_changed = original[22] != changed[22]
    # Prevent a vacuous pass if the fixture ever stops producing a prefix fill.
    fixture_checked = first_prefix[0] == [(20, 'ENTRY_EXAMPLE', 'buy-20')]
    fixture_checked = fixture_checked and [(event['kind'], event['session']) for event in first_prefix[1]] == [
        ('created', 20), ('accepted', 20), ('fill', 21)]
    return {
        'spec': spec,
        'python_artifact': ('# Review only: this text is not executed by the validator.\n'
                            'from marketlab.research_spec import run_research_spec\n'
                            "spec = {'version': 1, 'experiment': 'future_path_invariance', "
                            f"'future_close': {spec['future_close']}}}\n"
                            'result = run_research_spec(spec)  # trusted fixed implementation\n'
                            "assert result['verified'] and result['prefix_decisions_equal']\n"
                            "assert result['prefix_events_equal'] and result['future_changed']\n"),
        'mode': 'SYNTHETIC_ONLY', 'verified': bool(fixture_checked and future_changed
                                                  and decisions_equal and events_equal),
        'fixture_checked': fixture_checked, 'future_changed': future_changed,
        'prefix_decisions_equal': decisions_equal, 'prefix_events_equal': events_equal,
        'prefix_decisions': first_prefix[0], 'prefix_events': len(first_prefix[1]),
        'baseline_future_decisions': first_decisions[len(first_prefix[0]):],
        'modified_future_decisions': other_decisions[len(other_prefix[0]):],
        'baseline_future_events': len(first_events) - len(first_prefix[1]),
        'modified_future_events': len(other_events) - len(other_prefix[1]),
        'real_data_loaded': False, 'network_calls': 0, 'model_code_executed': False,
        'performance_computed': False, 'parameter_search_performed': False,
        'limitations': ['One invented 24-session path and a fixed teaching rule; not a market test.',
                        'Prefix evidence is through session 21; later decisions may differ.',
                        'No strategy effectiveness or real-world execution claim.'],
    }
