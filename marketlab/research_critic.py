"""Independent, read-only research critique; never author hypotheses or orders."""
from __future__ import annotations

import re
import math
from datetime import date
from itertools import product


FAMILIES = {
    'trend_following': ('Whipsaw and prolonged drawdown across changing regimes.',
                        'Gap/slippage and delayed exits can defeat a trailing signal.'),
    'breakout': ('False breakouts and crowded entry gaps can dominate a close-only edge.',
                 'Execution at next open and regime-dependent follow-through require separate checks.'),
    'mean_reversion': ('Falling-knife and tail losses can overwhelm frequent small wins.',
                       'Averaging down, capacity and adverse overnight gaps require explicit limits.'),
}
CHECKS = ('data_quality', 'lookahead', 'search', 'oos', 'cost_dividends',
          'failure_conditions', 'evidence_alignment')
_SHA = re.compile(r'^[0-9a-f]{64}$')


def _check(verdict, *reasons):
    return {'verdict': verdict, 'reasons': list(reasons)}


def _grid_matches(grid, candidates):
    if (not isinstance(grid, dict) or not isinstance(candidates, list)
            or not grid or any(not isinstance(values, list) or not values for values in grid.values())):
        return False
    try:
        expected = {tuple(zip(grid, values)) for values in product(*grid.values())}
        observed = [tuple((key, item['config'][key]) for key in grid)
                    for item in candidates if isinstance(item, dict) and isinstance(item.get('config'), dict)
                    and set(item['config']) == set(grid)]
        return len(expected) == len(candidates) == len(observed) and set(observed) == expected
    except (TypeError, KeyError):
        return False


def _selected_by_validation(candidates, selected):
    try:
        def rank(item):
            metric = item['validation']['pooled']
            sharpe, drawdown = metric['sharpe'], metric['max_drawdown']
            if sharpe is not None and (type(sharpe) not in (float, int) or not math.isfinite(sharpe)):
                raise ValueError('invalid Sharpe')
            if type(drawdown) not in (float, int) or not 0 <= drawdown <= 1:
                raise ValueError('invalid drawdown')
            config = item['config']
            return (float('-inf') if sharpe is None else sharpe, -drawdown,
                    *(-config[key] for key in ('entry_lookback', 'exit_lookback', 'max_holding_days')))
        return max(candidates, key=rank)['config'] == selected
    except (KeyError, TypeError, ValueError):
        return False


def _disjoint(validation, test):
    try:
        return (all(isinstance(window, list) and len(window) == 2 for window in (validation, test))
                and all(date.fromisoformat(day).isoformat() == day
                        for window in (validation, test) for day in window)
                and validation[0] <= validation[1] < test[0] <= test[1])
    except (TypeError, ValueError):
        return False


def _diagnostic_review(plan, result, provenance, permissions, history):
    """Review one V2 retrospective diagnostic, never a strategy OOS test."""
    checks = {}
    availability = plan.get('data_availability')
    hashes = availability.get('raw_sha256') if isinstance(availability, dict) else None
    inputs = provenance.get('inputs')
    archived = ({name: row.get('raw_sha256') for name, row in inputs.items()}
                if isinstance(inputs, dict) and all(isinstance(row, dict) for row in inputs.values()) else None)
    permitted = (permissions.get('status') == 'granted'
                 and permissions.get('derived_historical_use') is True
                 and isinstance(permissions.get('permitted_purposes'), list)
                 and 'derived_historical_use' in permissions['permitted_purposes']
                 and permissions.get('live_trading') is False
                 and isinstance(plan.get('permission'), dict)
                 and plan['permission'].get('allowed') is True)
    if (not isinstance(hashes, dict) or not hashes
            or not all(isinstance(value, str) and _SHA.fullmatch(value) for value in hashes.values())
            or hashes != archived or not permitted):
        checks['data_quality'] = _check('fail', 'Frozen input hashes, provenance and local permission must agree.')
    else:
        checks['data_quality'] = _check('caution', 'Raw source identity established; calendar, issuer events and upstream rights remain unverified.')
    variables = plan.get('variables')
    if (not isinstance(variables, dict) or 'previous 20 closes' not in str(variables.get('entry_signal'))
            or 'exclude event close' not in str(variables.get('volatility'))
            or result.get('lookahead_detected') is True):
        checks['lookahead'] = _check('fail', 'Signal and volatility must use preceding closes only; future close is an outcome label.')
    else:
        checks['lookahead'] = _check('caution', 'Prior-bar features declared; forward-ten close is diagnosis only, not a trading signal.')
    budget, use = plan.get('resource_budget'), result.get('resource_use')
    if (plan.get('parameter_search') is not False or not isinstance(budget, dict)
            or budget.get('max_trials') != 1 or type(budget.get('max_input_bars')) is not int
            or budget['max_input_bars'] < 1 or (use is not None and
            (not isinstance(use, dict) or use.get('trials') != 1
             or type(use.get('input_bars')) is not int or not 0 <= use['input_bars'] <= budget['max_input_bars']))):
        checks['search'] = _check('fail', 'Diagnostic must use one trial within frozen input budget.')
    else:
        checks['search'] = _check('pass', 'One fixed diagnostic; no parameter search or test-based ranking.')
    windows = plan.get('windows')
    windows = windows if isinstance(windows, dict) else {}
    diagnostic, forbidden = windows.get('diagnostic'), windows.get('revealed_test_forbidden')
    evaluation = result.get('evaluation')
    if (not _disjoint(windows.get('threshold_estimation'), diagnostic)
            or not _disjoint(diagnostic, forbidden)
            or forbidden != ['2024-01-01', '2025-12-31']
            or any(row.get('test_used_for_revision') is True for row in history or [])
            or isinstance(evaluation, dict) and evaluation.get('independent_oos_evidence') is not False):
        checks['oos'] = _check('fail', 'Training/diagnostic overlap, revealed test use or false independent-OOS label.')
    else:
        checks['oos'] = _check('caution', '2023 is reused retrospective validation; 2024-25 test is forbidden, not evidence.')
    if ('No fills or trading P&L' not in str(plan.get('commission_slippage_claim'))
            or 'exclude cash distributions' not in str(plan.get('dividend_policy'))
            or result.get('trading_pnl_claim') is True):
        checks['cost_dividends'] = _check('fail', 'Event-close diagnostic cannot claim executable P&L or total return.')
    else:
        checks['cost_dividends'] = _check('caution', 'Forward-close labels exclude fills, costs and cash distributions.')
    groups = result.get('result')
    if groups is None:
        checks['failure_conditions'] = _check('caution', 'Plan frozen; group evidence awaits execution.')
    elif not isinstance(groups, dict) or set(groups) != set(hashes or {}):
        checks['failure_conditions'] = _check('fail', 'Both frozen ETF group results required.')
    else:
        try:
            enough = all(type(row['high_count']) is int and type(row['low_count']) is int
                         and row['high_count'] >= 3 and row['low_count'] >= 3 for row in groups.values())
            support = enough and all(type(row['high_minus_low']) in (float, int)
                                     and math.isfinite(row['high_minus_low'])
                                     and row['high_minus_low'] < 0 for row in groups.values())
            consistent = (isinstance(evaluation, dict)
                          and evaluation.get('sufficient_group_observations') is enough
                          and evaluation.get('fixed_hypothesis_supported_descriptively') is support
                          and evaluation.get('status') == ('descriptive_support_only' if support else 'inconclusive_or_falsified'))
        except (KeyError, TypeError, ValueError):
            consistent, support = False, False
        checks['failure_conditions'] = (_check('caution' if support else 'fail',
            'Only descriptive support, not independent efficacy.' if support else
            'Frozen group-count/sign criterion failed.') if consistent else
            _check('fail', 'Reported evaluation does not reproduce group-count/sign criterion.'))
    claim = result.get('claim') or result.get('conclusion') or ''
    fingerprint = result.get('data_fingerprints')
    code = result.get('code_fingerprints')
    if (groups is not None and (fingerprint != hashes or not isinstance(code, dict) or not code
                                or any(not isinstance(value, str) or not _SHA.fullmatch(value)
                                       for value in code.values()))
            or not isinstance(claim, str)
            or any(word in claim.lower() for word in ('guaranteed', 'profitable strategy', 'live ready',
                                                     '保证盈利', '实盘可用', '样本外证实'))):
        checks['evidence_alignment'] = _check('fail', 'Fingerprint mismatch or efficacy claim exceeds retrospective evidence.')
    else:
        checks['evidence_alignment'] = _check('caution', 'Overlapping event horizons are descriptive, not independent trade evidence.')
    family = plan.get('strategy_family')
    a7 = {'strategy_family': family or 'unspecified',
          'risk_flags': list(FAMILIES.get(family, ('Unknown strategy-family risk.',))),
          'evaluation_criteria': ['Prior-bar features', 'Frozen input and trial budget',
                                  'Disjoint training/diagnosis', 'Untouched revealed test', 'No P&L claim']}
    a8 = {'attribution': 'retrospective_descriptive_only',
          'diagnosis': [reason for check in checks.values() if check['verdict'] == 'fail'
                        for reason in check['reasons']],
          'required_records': ['frozen plan', 'source hashes', 'resource use', 'group counts', 'prior reviews']}
    status = 'reject' if any(check['verdict'] == 'fail' for check in checks.values()) else 'review_only'
    return {'status': status, 'checks': checks, 'a7_risk': a7, 'a8_attribution': a8,
            'allowed_claims': ['2023 retrospective close-only descriptive pattern'] if status != 'reject' else [],
            'prohibited_claims': ['Independent OOS efficacy', 'Tradeable profitability',
                                  'Dividend-adjusted total return', 'Paper/live trading approval']}


def evaluate_research(frozen_plan: dict, raw_result: dict, provenance: dict,
                      permissions: dict, history: list | None = None) -> dict:
    """Return structured A7/A8 review without changing the input research evidence.

    Accepts a frozen study plan, *unmodified* engine result, archived source
    provenance, local permission record and optional earlier review history.
    Unknown evidence is a limitation, never assumed to have passed.
    """
    if (not all(type(value) is dict for value in (frozen_plan, raw_result, provenance, permissions))
            or history is not None and (type(history) is not list or any(type(item) is not dict for item in history))):
        raise ValueError('critic inputs must be dictionaries and optional list of records')
    if frozen_plan.get('schema_version') == 2 and frozen_plan.get('kind') == 'volatility_regime_diagnostic':
        return _diagnostic_review(frozen_plan, raw_result, provenance, permissions, history)
    checks = {}
    sources = provenance.get('inputs')
    if not isinstance(sources, dict) or not sources or any(
            not isinstance(item, dict) or not isinstance(item.get('raw_sha256'), str)
            or not _SHA.fullmatch(item['raw_sha256']) for item in sources.values()):
        checks['data_quality'] = _check('fail', 'Missing source-file SHA-256 provenance; data cannot be traced.')
    elif any(item.get('test_status') == 'eligible' and item.get('quality_status') == 'failed'
             for item in sources.values()):
        checks['data_quality'] = _check('fail', 'A tested source failed data quality checks.')
    else:
        excluded = [name for name, item in sources.items()
                    if item.get('test_status') == 'excluded_due_unresolved_adjustment']
        checks['data_quality'] = (_check('caution', f'Unresolved adjustment excludes test source(s): {", ".join(excluded)}.',
                                         'SHA-256 proves identity, not exchange-calendar or issuer-action completeness.')
                                  if excluded else _check('caution', 'Source bytes identified but calendar, issuer actions and upstream independence are unverified.'))
    authorized = (permissions.get('status') == 'granted'
                  and permissions.get('derived_historical_use') is True
                  and isinstance(permissions.get('permitted_purposes'), list)
                  and 'derived_historical_use' in permissions['permitted_purposes']
                  and permissions.get('live_trading') is False
                  and frozen_plan.get('network_collection') is False)
    if not authorized:
        checks['data_quality'] = _check('fail', 'No matching local historical-use permission and research boundary.')
    if raw_result.get('lookahead_detected') is True or frozen_plan.get('signal_timing') == 'same_bar_future':
        checks['lookahead'] = _check('fail', 'Future-bar information is used in a prior decision.')
    elif (frozen_plan.get('signal_timing') == 'next_open'
          or 'next-open' in frozen_plan.get('strategy', '')) and _SHA.fullmatch(str(provenance.get('engine_sha256', ''))):
        checks['lookahead'] = _check('caution', 'Next-open intent and engine hash recorded; causal replay is not independently certified.')
    else:
        checks['lookahead'] = _check('fail', 'No traceable prior-close decision / next-open execution evidence.')
    grid = frozen_plan.get('parameter_grid')
    candidates = raw_result.get('candidates')
    frozen = frozen_plan.get('parameters_frozen_before_performance_evaluation') is True
    if raw_result.get('selected') is not None:
        if (not frozen or not _grid_matches(grid, candidates) or len(candidates) != 8
                or raw_result.get('selected') not in [item['config'] for item in candidates]):
            checks['search'] = _check('fail', 'Search result is not bound to the frozen eight-candidate plan.')
        elif raw_result.get('test_used_for_selection') is True or not _selected_by_validation(candidates, raw_result['selected']):
            checks['search'] = _check('fail', 'Selection differs from frozen validation Sharpe/drawdown/lexicographic ranking or used test data.')
        else:
            checks['search'] = _check('pass', 'Frozen grid and validation-only ranking reproduce the selected configuration.')
    elif candidates:
        checks['search'] = _check('fail', 'Candidate evaluation exists without a frozen selection record.')
    else:
        checks['search'] = (_check('pass', 'Single frozen baseline only; no parameter comparison.')
                            if frozen and raw_result.get('baseline') == frozen_plan.get('baseline_parameters')
                            else _check('caution', 'No verifiable frozen baseline or search record.'))
    test = raw_result.get('selected_test', raw_result.get('test'))
    validation = frozen_plan.get('validation')
    test_window = frozen_plan.get('test')
    repeated = any(entry.get('test_used_for_revision') is True for entry in history or [])
    symbols = (test.get('per_symbol') if isinstance(test.get('per_symbol'), dict) else test) if isinstance(test, dict) else {}
    if not _disjoint(validation, test_window) or repeated:
        checks['oos'] = _check('fail', 'Missing disjoint frozen holdout or test reused for a revision.')
    elif not isinstance(test, dict):
        checks['oos'] = _check('caution', 'Holdout was predeclared but no test result is present.')
    elif symbols.get('sh.510500') != {'status': 'excluded_due_unresolved_adjustment'}:
        checks['oos'] = _check('fail', 'Unresolved 510500 adjustment was not excluded from test.')
    else:
        checks['oos'] = _check('caution', 'One frozen 510300 holdout; no independent second-ETF test or future replication.')
    measured = symbols.get('sh.510300', {})
    if raw_result.get('return_basis') != 'price_only' or not isinstance(measured, dict):
        checks['cost_dividends'] = _check('fail', 'Return basis and cost inputs cannot be reconciled.')
    elif all(isinstance(measured.get(key), (int, float)) and not isinstance(measured[key], bool)
             and math.isfinite(measured[key]) and measured[key] >= 0
             for key in ('total_commission', 'total_slippage', 'total_cost',
                         'turnover_ratio_gross_notional_over_mean_equity')):
        checks['cost_dividends'] = _check('caution', 'Costs and turnover are reported, but cash distributions and actual fills are not verified; price-only returns.')
    else:
        checks['cost_dividends'] = _check('fail', 'Missing explicit fees, slippage, turnover or price-only basis.')
    improvement = raw_result.get('improvement_criteria_passed')
    reasons = raw_result.get('failure_reasons')
    if raw_result.get('selected') is None:
        checks['failure_conditions'] = _check('caution', 'Baseline-only stage cannot establish an improvement.')
    elif type(improvement) is not bool or not isinstance(reasons, list) or improvement == bool(reasons):
        checks['failure_conditions'] = _check('fail', 'Missing or inconsistent preregistered failure assessment.')
    elif improvement:
        checks['failure_conditions'] = _check('caution', 'Predeclared thresholds passed in one test; statistical replication still absent.')
    else:
        checks['failure_conditions'] = _check('fail', 'Predeclared improvement criteria failed: ' + '; '.join(map(str, reasons)))
    claim = raw_result.get('claim') or raw_result.get('conclusion') or ''
    if not isinstance(claim, str):
        checks['evidence_alignment'] = _check('fail', 'Claim must be plain text for independent review.')
    elif any(token in claim.lower() for token in ('proven profitable', 'guaranteed', 'live ready', '全市场有效', '保证盈利', '实盘可用')):
        checks['evidence_alignment'] = _check('fail', 'Claim exceeds a local price-only, single-holdout research record.')
    else:
        checks['evidence_alignment'] = _check('caution', 'Only bounded descriptive price-only evidence; no generalization or trading approval.')
    family = frozen_plan.get('strategy_family')
    if family is None and 'breakout' in frozen_plan.get('strategy', '').lower():
        family = 'breakout'
    family_risks = FAMILIES.get(family)
    family_criteria = {
        'trend_following': ['Regime-specific trend persistence', 'Whipsaw frequency and duration-adjusted drawdown'],
        'breakout': ['False-breakout rate and subsequent follow-through', 'Gap sensitivity and entry capacity'],
        'mean_reversion': ['Tail-loss and adverse-excursion distribution', 'Reversal latency and exposure caps'],
    }
    a7 = {'strategy_family': family or 'unspecified',
          'risk_flags': list(family_risks or ('Strategy family must be declared before family-specific risk can be assessed.',)),
          'evaluation_criteria': family_criteria.get(family, []) +
                                 ['Complete scoped data', 'Frozen compute budget', 'Untouched out-of-sample holdout'],
          'hard_limits': ['No orders, leverage or trading approval from this review.',
                          'No expansion beyond frozen data/compute budget, permission and holdout.',
                          'Stop if data quality fails, holdout is reused, or execution assumptions are contradicted.']}
    a8 = {'attribution': 'descriptive_only',
          'required_records': ['frozen plan', 'source hashes', 'costs', 'baseline',
                               'disjoint holdout', 'failure reasons', 'prior reviews'],
          'diagnosis': [reason for check in checks.values() for reason in check['reasons']
                        if check['verdict'] == 'fail']}
    status = ('reject' if any(check['verdict'] == 'fail' for check in checks.values())
              else 'qualified' if all(check['verdict'] == 'pass' for check in checks.values())
              else 'review_only')
    return {'status': status, 'checks': checks, 'a7_risk': a7, 'a8_attribution': a8,
            'allowed_claims': ['Bounded, local, price-only descriptive comparison'] if status != 'reject' else [],
            'prohibited_claims': ['Guaranteed profitability', 'Generalization to all ETFs or regimes',
                                  'Authorized paper/live trading', 'Verified total return']}


critic_review = evaluate_research
