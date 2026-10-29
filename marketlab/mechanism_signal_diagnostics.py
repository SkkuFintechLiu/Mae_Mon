"""Pure frozen-signal diagnostics over supplied development bars and recorded pilot trades."""
from __future__ import annotations

from collections import Counter, defaultdict
import json
import math

from .backtest import _can_fill_open
from .research_mechanisms import SPECS, _validate, signals

_NAMES = {spec["name"] for spec in SPECS} | {"breakout_only"}


def _trace(rows, mechanism, start):
    trace, events = [], []
    pending, level, touched = None, None, False
    consecutive, armed, confirmation_start = 0, True, None
    for i, bar in enumerate(rows):
        day, close = bar["date"], bar["close"]
        row = {"date": day, "signal": False, "evaluation_active": day >= start}
        if day < start:
            row["prewarm_state_advanced"] = False
            trace.append(row)
            continue
        if mechanism == "breakout_only":
            row["signal"] = i >= 20 and close > max(b["close"] for b in rows[i - 20:i])
        elif mechanism == "breakout_retest_reclaim":
            row.update(pending_start_date=rows[pending]["date"] if pending is not None else None,
                       pending_level=level, touched_before=touched)
            if pending is not None and i - pending > 5:
                events.append({"event": "expired", "date": day, "origin_date": rows[pending]["date"]})
                pending, level, touched = None, None, False
            if pending is not None:
                if touched and close > level and close > rows[i - 1]["close"]:
                    row.update(signal=True, origin_date=rows[pending]["date"],
                               confirmation_sessions=i - pending,
                               confirmation_price_move=close / rows[pending]["close"] - 1)
                    events.append({"event": "confirmed", "date": day, "origin_date": rows[pending]["date"]})
                    pending, level, touched = None, None, False
                elif bar["low"] <= level * 1.005 and close >= level:
                    touched = True
                    events.append({"event": "touch", "date": day, "origin_date": rows[pending]["date"]})
            elif i >= 20 and close > max(b["close"] for b in rows[i - 20:i]):
                pending, level, touched = i, max(b["close"] for b in rows[i - 20:i]), False
                events.append({"event": "breakout_started", "date": day, "level": level})
            row.update(touched_after=touched, pending_after=rows[pending]["date"] if pending is not None else None)
        elif mechanism == "range_downside_reclaim":
            row.update(pending_start_date=rows[pending]["date"] if pending is not None else None,
                       pending_level=level, feature_warmup_insufficient=i < 60)
            if i >= 60:
                current_return = close / rows[i - 60]["close"] - 1
                row.update(current_return_60=current_return, current_regime_allowed=abs(current_return) <= 0.05)
                if pending is not None:
                    reasons = (["expired_after_3_sessions"] if i - pending > 3 else [])
                    reasons += ["current_regime_outside_5pct"] if abs(current_return) > 0.05 else []
                    if reasons:
                        events.append({"event": "cancelled", "date": day, "origin_date": rows[pending]["date"], "reasons": reasons})
                        pending, level = None, None
                    elif close > level and close > rows[i - 1]["close"]:
                        row.update(signal=True, origin_date=rows[pending]["date"],
                                   confirmation_sessions=i - pending,
                                   confirmation_price_move=close / rows[pending]["close"] - 1)
                        events.append({"event": "reclaimed", "date": day, "origin_date": rows[pending]["date"]})
                        pending, level = None, None
                if pending is None and i >= 61:
                    prior_return = rows[i - 1]["close"] / rows[i - 61]["close"] - 1
                    downside_level = min(b["close"] for b in rows[i - 20:i])
                    row.update(prior_return_60=prior_return, prior_regime_allowed=abs(prior_return) <= 0.05,
                               downside_level=downside_level, downside_break=close < downside_level)
                    if abs(prior_return) <= 0.05 and close < downside_level:
                        pending, level = i, downside_level
                        events.append({"event": "downside_started", "date": day, "level": level})
            row["pending_after"] = rows[pending]["date"] if pending is not None else None
        else:
            row.update(armed_before=armed, consecutive_before=consecutive, feature_warmup_insufficient=i < 60)
            if i >= 60:
                trailing_return = close / rows[i - 60]["close"] - 1
                row["return_60"] = trailing_return
                if trailing_return <= 0:
                    if not armed:
                        events.append({"event": "rearmed", "date": day})
                    consecutive, armed, confirmation_start = 0, True, None
                elif trailing_return > 0.05:
                    if consecutive == 0:
                        confirmation_start = i
                    consecutive += 1
                    if armed and consecutive >= 3:
                        row.update(signal=True, origin_date=rows[confirmation_start]["date"],
                                   confirmation_sessions=i - confirmation_start,
                                   confirmation_price_move=close / rows[confirmation_start]["close"] - 1)
                        events.append({"event": "confirmed", "date": day, "origin_date": rows[confirmation_start]["date"]})
                        armed = False
                else:
                    consecutive, confirmation_start = 0, None
            row.update(armed_after=armed, consecutive_after=consecutive,
                       positive_disarmed=not armed and row.get("return_60", 0) > 0)
        trace.append(row)
    if pending is not None:
        events.append({"event": "fold_end_pending_censored", "date": rows[-1]["date"], "origin_date": rows[pending]["date"]})
    if mechanism != "breakout_only" and [row["signal"] for row in trace] != signals(rows, mechanism, evaluation_start=start):
        raise ValueError("diagnostic trace diverges from frozen signals: " + mechanism)
    return trace, events


def _annotate_trades(rows, cell, source, delay):
    indices = {bar["date"]: i for i, bar in enumerate(rows)}
    annotated = []
    for trade in cell["trades"]:
        scheduled = indices.get(trade["entry_signal_date"])
        if scheduled is None or scheduled < delay:
            raise ValueError("recorded signal date cannot be mapped to supplied bars")
        origin = scheduled - delay
        entry = indices.get(trade["entry_date"], -1)
        if (not source[origin] or entry != scheduled + 1 or entry >= len(rows) - 1
                or rows[scheduled]["date"] < cell["metrics"]["validation_window"][0]
                or indices.get(trade["exit_date"], -1) <= entry):
            raise ValueError("recorded fill does not follow its original close-time signal and T+1 window")
        annotated.append({**trade, "scheduled_signal_date": trade["entry_signal_date"],
                          "origin_signal_date": rows[origin]["date"],
                          "origin_before_fold": rows[origin]["date"] < cell["metrics"]["validation_window"][0],
                          "signal_to_entry_sessions": indices[trade["entry_date"]] - origin,
                          "entry_session_index": indices[trade["entry_date"]],
                          "exit_session_index": indices[trade["exit_date"]],
                          "signal_close_to_entry_reference_move": trade["entry_reference_price"] / rows[origin]["close"] - 1})
    origins = [trade["origin_signal_date"] for trade in annotated]
    if len(set(origins)) != len(origins):
        raise ValueError("multiple recorded entries share one original signal")
    return annotated


def _signal_ledger(rows, source, trades, start, delay):
    entries = {trade["origin_signal_date"]: trade for trade in trades}
    ledger = []
    for origin, active in enumerate(source):
        scheduled = origin + delay
        if not active:
            continue
        if scheduled >= len(rows):
            if rows[origin]["date"] >= start:
                ledger.append({"origin_signal_date": rows[origin]["date"], "scheduled_signal_date": None,
                               "origin_before_fold": False, "disposition": "delayed_schedule_beyond_fold"})
            continue
        if rows[scheduled]["date"] < start:
            continue
        day = rows[scheduled]["date"]
        if rows[origin]["date"] in entries:
            reason = "recorded_fill"
        elif scheduled < 20:
            reason = "engine_entry_lookback_warmup"
        elif scheduled >= len(rows) - 2:
            reason = "no_nonterminal_next_open"
        elif any(trade["entry_date"] <= day < trade["exit_date"] for trade in trades):
            reason = "occupied_by_recorded_position"
        elif not _can_fill_open(rows[scheduled + 1]["open"], rows[scheduled]):
            reason = "next_open_blocked_10pct_proxy"
        else:
            reason = "unresolved_cash_lot_or_pending_execution_ledger_unavailable"
        ledger.append({"origin_signal_date": rows[origin]["date"], "scheduled_signal_date": day,
                       "origin_before_fold": rows[origin]["date"] < start, "disposition": reason})
    return ledger


def _compare_scenarios(primary, other, ledger):
    left = {trade["origin_signal_date"]: trade for trade in primary}
    right = {trade["origin_signal_date"]: trade for trade in other}
    dispositions = {row["origin_signal_date"]: row["disposition"] for row in ledger}
    pairs = []
    fields = ("entry_reference_price", "exit_reference_price", "quantity", "net_profit", "total_cost", "holding_days")
    for origin in sorted(set(left) | set(right)):
        a, b = left.get(origin), right.get(origin)
        decomposition = None
        if a and b:
            mean_quantity = (a["quantity"] + b["quantity"]) / 2
            decomposition = {"entry_reference_effect": -mean_quantity * (b["entry_reference_price"] - a["entry_reference_price"]),
                             "exit_reference_effect": mean_quantity * (b["exit_reference_price"] - a["exit_reference_price"]),
                             "quantity_effect": (b["quantity"] - a["quantity"]) * (
                                 (a["exit_reference_price"] + b["exit_reference_price"]) / 2 -
                                 (a["entry_reference_price"] + b["entry_reference_price"]) / 2),
                             "cost_effect": -(b["total_cost"] - a["total_cost"])}
            explained = sum(decomposition.values())
            observed = b["net_profit"] - a["net_profit"]
            decomposition.update(observed_net_profit_difference=observed, identity_residual=observed - explained,
                                 identity_verified=math.isclose(observed, explained, rel_tol=0, abs_tol=1e-6),
                                 entry_clock_shift_sessions=b["entry_session_index"] - a["entry_session_index"],
                                 exit_clock_shift_sessions=b["exit_session_index"] - a["exit_session_index"])
            if not decomposition["identity_verified"]:
                raise ValueError("recorded trade PNL/cost cannot satisfy the paired accounting identity")
        pairs.append({"origin_signal_date": origin, "matched": a is not None and b is not None,
                      "symmetric_midpoint_accounting": decomposition,
                      "primary": a, "scenario": b,
                      "scenario_missing_disposition": dispositions.get(origin) if b is None else None,
                      "differences_scenario_minus_primary": {field: b[field] - a[field] for field in fields} if a and b else None,
                      "same_exit_date": a["exit_date"] == b["exit_date"] if a and b else None})
    return pairs


def diagnose_signals(bars, cells):
    """Inspect one symbol's supplied folds; never load data, run an engine or write state."""
    _validate(bars)
    if not bars or not isinstance(cells, list) or not cells:
        raise ValueError("nonempty development bars and frozen cells required")
    if any(not "2018-01-01" <= bar["date"] <= "2021-12-31" for bar in bars):
        raise ValueError("only supplied 2018-2021 development observations are permitted")
    symbols = {cell["symbol"] for cell in cells}
    if len(symbols) != 1 or any(bar.get("symbol", next(iter(symbols))) not in symbols for bar in bars):
        raise ValueError("diagnostics require exactly one symbol")
    groups = defaultdict(list)
    identities = set()
    for cell in cells:
        identity = (cell["fold"], cell["mechanism"], cell["scenario"])
        if (cell["mechanism"] not in _NAMES or cell["scenario"] not in {"primary", "cost_stress", "entry_delay_stress"}
                or cell["fold"] not in {"2019", "2020", "2021"} or identity in identities
                or cell.get("execution", {}).get("performed") is not True):
            raise ValueError("unique, actually executed frozen mechanism/scenario cells required")
        if cell["metrics"]["round_trips"] != len(cell["trades"]):
            raise ValueError("trade count does not match frozen metrics")
        identities.add(identity)
        groups[cell["fold"]].append(cell)
    output, range_distribution = {}, []
    for year, group in sorted(groups.items()):
        start, end = year + "-01-01", year + "-12-31"
        rows = [bar for bar in bars if bar["date"] <= end]
        if not rows or not any(bar["date"] >= start for bar in rows):
            raise ValueError("no supplied observations in the requested fold")
        by_name = {name: _trace(rows, name, start) for name in sorted({cell["mechanism"] for cell in group} | {"breakout_only"})}
        baseline_full = [i >= 20 and bar["close"] > max(b["close"] for b in rows[i - 20:i]) for i, bar in enumerate(rows)]
        sources = {name: [row["signal"] for row in trace] for name, (trace, _) in by_name.items()}
        annotated, ledgers, comparisons = {}, {}, {}
        for cell in group:
            name, scenario = cell["mechanism"], cell["scenario"]
            if cell["metrics"]["validation_window"] != [start, end]:
                raise ValueError("frozen cell window does not match fold")
            delay = int(scenario == "entry_delay_stress")
            source = baseline_full if name == "breakout_only" else sources[name]
            trades = _annotate_trades(rows, cell, source, delay)
            annotated[(name, scenario)] = trades
            ledgers[(name, scenario)] = _signal_ledger(rows, source, trades, start, delay)
            if name == "range_downside_reclaim":
                range_distribution.append({"symbol": cell["symbol"], "fold": year, "scenario": scenario,
                                           "trade_count": len(trades), "trades": trades})
        for name in by_name:
            primary = annotated.get((name, "primary"))
            if primary is not None:
                comparisons[name] = {scenario: _compare_scenarios(primary, annotated[(name, scenario)], ledgers[(name, scenario)])
                                     for scenario in ("cost_stress", "entry_delay_stress") if (name, scenario) in annotated}
        baseline_trades = {trade["origin_signal_date"]: trade for trade in annotated.get(("breakout_only", "primary"), [])}
        observations = []
        for i, active in enumerate(sources["breakout_only"]):
            if not active:
                continue
            finish = next((j for j in range(i + 1, len(rows)) if j >= 10 and rows[j]["close"] < min(b["low"] for b in rows[j - 10:j])), None)
            until = finish if finish is not None else len(rows) - 1
            trade = baseline_trades.get(rows[i]["date"])
            mechanisms = {}
            for name in by_name:
                if name == "breakout_only":
                    continue
                later = [row for row in by_name[name][0][i:until + 1] if row["signal"]]
                mechanisms[name] = {"same_day_signal": sources[name][i],
                                    "related_confirmations_from_this_event": [row["date"] for row in later if row.get("origin_date") == rows[i]["date"]],
                                    "subsequent_signals_in_posthoc_trend_window": [row["date"] for row in later],
                                    "baseline_trade_absent_same_day_signal": trade is not None and not sources[name][i]}
            observations.append({"signal_date": rows[i]["date"], "recorded_baseline_trade": trade,
                                 "recorded_baseline_outcome": ("profit" if trade["net_profit"] > 0 else "loss" if trade["net_profit"] < 0 else "flat") if trade else None,
                                 "posthoc_trend_sessions": until - i, "trend_censored_at_fold_end": finish is None,
                                 "first_close_below_previous_10_lows_date": rows[finish]["date"] if finish is not None else None,
                                 "mechanisms": mechanisms})
        filter_summary = {}
        for name in by_name:
            if name == "breakout_only":
                continue
            absent = [row for row in observations if row["recorded_baseline_trade"] is not None
                      and not row["mechanisms"][name]["same_day_signal"]]
            filter_summary[name] = {"baseline_recorded_trade_count": len(baseline_trades),
                                    "absent_same_day_recorded_outcomes": dict(Counter(row["recorded_baseline_outcome"] for row in absent)),
                                    "absent_same_day_recorded_net_profit_sum": sum(row["recorded_baseline_trade"]["net_profit"] for row in absent),
                                    "interpretation": "Observed baseline trades lacking a coincident new signal; later confirmations may still participate. Not causal savings or missed counterfactual profits."}
        mechanisms = {}
        for name, (trace, events) in by_name.items():
            evaluation_rows = [row for row in trace if row["evaluation_active"]]
            mechanisms[name] = {"trace_matches_frozen_signals": True, "daily_trace": trace, "events": events,
                                "counts": {"evaluation_sessions": len(evaluation_rows),
                                           "signals": sum(row["signal"] for row in trace),
                                           "feature_warmup_insufficient": sum(row.get("feature_warmup_insufficient", False) for row in evaluation_rows),
                                           "prior_regime_arm_checks": sum("prior_regime_allowed" in row for row in evaluation_rows),
                                           "current_regime_allowed": sum(row.get("current_regime_allowed", False) for row in evaluation_rows),
                                           "prior_regime_allowed": sum(row.get("prior_regime_allowed", False) for row in evaluation_rows),
                                           "prior_regime_blocked": sum(row.get("prior_regime_allowed") is False for row in evaluation_rows),
                                           "downside_breaks_at_arm_checks": sum(row.get("downside_break", False) for row in evaluation_rows),
                                           "positive_disarmed_sessions": sum(row.get("positive_disarmed", False) for row in evaluation_rows),
                                           "hysteresis_blocked_above_threshold": sum(row.get("armed_before") is False and row.get("return_60", 0) > 0.05 for row in evaluation_rows),
                                           "cancellation_reasons": dict(Counter(reason for event in events for reason in event.get("reasons", []))),
                                           "events": dict(Counter(event["event"] for event in events))},
                                "scenarios": {scenario: {"trades": annotated[(name, scenario)],
                                                          "signal_ledger": ledgers[(name, scenario)],
                                                          "disposition_counts": dict(Counter(row["disposition"] for row in ledgers[(name, scenario)]))}
                                              for scenario in ("primary", "cost_stress", "entry_delay_stress") if (name, scenario) in annotated}}
        output[year] = {"mechanisms": mechanisms, "baseline_signal_observations": observations,
                        "baseline_trade_filter_summary": filter_summary,
                        "window": [start, end], "observed_end_date": rows[-1]["date"],
                        "unavailable_cell_comparisons": [name + ":" + scenario for name in by_name for scenario in
                                                         ("primary", "cost_stress", "entry_delay_stress") if (name, scenario) not in annotated],
                        "strict_origin_signal_scenario_pairs": comparisons}
    all_pairs = defaultdict(lambda: defaultdict(list))
    for fold in output.values():
        for name, scenarios in fold["strict_origin_signal_scenario_pairs"].items():
            for scenario, pairs in scenarios.items():
                all_pairs[name][scenario].extend(pairs)
    accounting = {}
    effect_fields = ("entry_reference_effect", "exit_reference_effect", "quantity_effect", "cost_effect")
    for name, scenarios in all_pairs.items():
        accounting[name] = {}
        for scenario, pairs in scenarios.items():
            matched = [pair for pair in pairs if pair["matched"]]
            summary = {field: sum(pair["symmetric_midpoint_accounting"][field] for pair in matched) for field in effect_fields}
            summary.update(matched_pairs=len(matched),
                           unmatched_primary=sum(pair["primary"] is not None and pair["scenario"] is None for pair in pairs),
                           unmatched_scenario=sum(pair["primary"] is None and pair["scenario"] is not None for pair in pairs),
                           paired_net_profit_difference=sum(pair["symmetric_midpoint_accounting"]["observed_net_profit_difference"] for pair in matched),
                           unmatched_net_profit_difference=sum((pair["scenario"]["net_profit"] if pair["scenario"] else 0) -
                                                               (pair["primary"]["net_profit"] if pair["primary"] else 0) for pair in pairs if not pair["matched"]),
                           all_recorded_net_profit_difference=sum((pair["scenario"]["net_profit"] if pair["scenario"] else 0) -
                                                                  (pair["primary"]["net_profit"] if pair["primary"] else 0) for pair in pairs),
                           identity_residual=sum(pair["symmetric_midpoint_accounting"]["identity_residual"] for pair in matched))
            accounting[name][scenario] = summary
    result = {"symbol": next(iter(symbols)), "folds": output,
              "scenario_pair_accounting": accounting,
              "range_trade_distribution": range_distribution,
              "range_primary_trade_count": sum(row["trade_count"] for row in range_distribution if row["scenario"] == "primary"),
              "execution": {"signals_recomputed": True, "backtests_performed": 0, "parameter_search": False, "database_writes": False},
              "limitations": ["Absent same-day signal labels recorded baseline winners/losers; this is not causal or counterfactual attribution.",
                              "Subsequent signals share a posthoc baseline trend window; overlapping windows are not independent observations.",
                              "Trend duration is baseline 20-close breakout through first close below preceding 10 lows, or disclosed fold-end censoring; never used for selection.",
                              "Delay pairs use original close-time signal, not recorded shifted scheduling date or trade order; unmatched fills are retained.",
                              "Paired PNL difference is a symmetric midpoint identity: -mean_quantity*entry_price_change + mean_quantity*exit_price_change + quantity_change*mean_reference_spread - cost_change. This is accounting, not causal attribution; shifted exits/T+1/holding clocks are disclosed, not assigned to buying expensive.",
                              "Unfilled signals without a position/terminal/open-proxy explanation remain unresolved: account and pending-order ledgers are unavailable.",
                              "Range primary counts sum only this symbol/folds; stress scenarios are repeated observations, not extra independent trades.",
                              "PNL sums span separately reset symbol/fold accounts, not an investable portfolio; missing cell comparisons remain explicit.",
                              "With partial supplied fold data, censoring occurs at observed_end_date, not an assumed exchange session calendar."]}
    json.dumps(result, allow_nan=False)
    return result
