"""Causal close-time volatility sizing prototype; synthetic evidence, not approval."""
from __future__ import annotations

from datetime import date, timedelta
import math
from statistics import stdev

from .backtest import _validate, run_backtest

SPEC = {
    "name": "single_sleeve_volatility_risk",
    "hypothesis": "Lagged volatility sizing and shock hysteresis may reduce downside risk, but must account for execution frictions and lost upside relative to the same-path fixed .30 control.",
    "lookback": 20, "annualization": 252,
    "estimator": "sample_sd_of_20_close_returns", "volatility_target": 0.10,
    "portfolio_cap": 0.30, "increase_bound": 0.02, "decrease_bound": 0.10,
    "rebalance_band": 0.01, "shock_return": 0.04, "shock_volatility": 0.60,
    "shock_weight": 0.05, "recovery_volatility": 0.40, "recovery_return": 0.02,
    "recovery_sessions": 3, "invalid_estimate_target": 0.0,
    "safety_exception": "invalid/missing/stale estimate immediately sets intended target zero; actual sales remain execution-constrained",
    "timing": "20 returns through close t; earliest execution open t+1",
    "scope": "single long-only sleeve; aggregate portfolio cap, not multiasset allocation",
}
A7 = {
    "id": "A7", "hypothesis": "Risk sizing can reduce drawdown in sustained downside volatility, but may lose rebound participation.",
    "control": "fixed .30 risk ceiling; same .02 target ramp from signal index 20, engine, evaluation start, delay, cash and costs; never waits for valid volatility or uses shock/hysteresis",
    "failure_criteria": {"causal_prefix_mismatches_max": 0, "same_open_order_mismatches_max": 0,
                         "negative_cash_count_max": 0, "t0_sales_count_max": 0,
                         "target_cap_excess_max": 0.0, "invalid_estimate_nonzero_target_count_max": 0},
    "opportunity_cost_metrics": ["return_difference_vs_fixed", "drawdown_difference_vs_fixed",
                                 "average_exposure_difference", "incremental_cost", "incremental_turnover",
                                 "upside_capture", "foregone_profit", "downside_loss_avoided"],
    "market_acceptance": "Not evaluated; synthetic mechanism checks cannot establish investment benefit.",
    "execution_contract": {
        "long_only": True, "lot_size": 100, "settlement": "FIFO T+1",
        "portfolio_aggregate_cap": 0.30, "single_sleeve_only": True,
        "target_increase_per_session_max": 0.02, "target_decrease_per_session_max": 0.10,
        "invalid_stale_missing_or_zero_volatility_target": 0.0,
        "safety_reset_exception": "Invalid estimate resets intended target immediately; realized liquidation may lag.",
        "per_adjustment_equity_budget": 0.05,
        "budget_basis": "Nominal slipped fill notional; buys also include commission. Allocation budget, NOT maximum loss.",
        "rebalance_band": 0.01, "cap_breach_repair_overrides_band": True,
        "reserve_ratio_default": 0.05, "minimum_execution_delay_sessions": 1,
        "gap_limit_proxy_absolute_return": 0.10, "prior_volume_participation_proxy": 0.01,
        "suspension_guard": "Explicit open_tradable=false blocks; prior zero volume also blocks.",
        "blocked_order_policy": "Retry newest eligible close-time target; never use current final OHLCV.",
        "protection_limit": "Gap/liquidity/delay can prevent reductions and cause passive cap/reserve breaches; not guaranteed protection.",
    },
}
A8 = {
    "id": "A8", "hypothesis": "Hysteresis and bounded recovery avoid instantaneous risk re-entry, at measurable opportunity cost.",
    "stress_cases": ["sustained_downside", "volatile_rally", "whipsaw", "gap", "suspension", "delay", "thin_liquidity"],
    "failure_criteria": {"increase_bound_excess_max": 1e-12, "non_safety_decrease_bound_excess_max": 1e-12,
                         "per_buy_budget_excess_max": 1e-8, "lot_remainder_max": 0,
                         "stale_estimate_nonzero_target_count_max": 0,
                         "blocked_open_fill_count_max": 0, "recovery_confirmations_min": 3},
    "opportunity_cost_metrics": ["defensive_state_sessions", "recovery_lags", "by_risk_state", "foregone_profit", "incremental_cost", "upside_capture"],
    "state_diagnostics": "Group by state known from signal i-execution_delay; cash warmup separate. Recovery lag is first shock to next normal, with unfinished episodes right-censored. State-conditioned returns include inherited overnight exposure, not causal treatment effects.",
    "failure_interpretation": "Lower exposure or lower synthetic drawdown alone is not superiority; a volatile rally can make fixed .30 better.",
    "market_gate": {
        "status": "NOT_EVALUATED", "frozen_before_market_runs": True,
        "mean_net_return_per_scenario_min_exclusive": 0.0,
        "annualized_volatility_ratio_max": 0.90, "downside_risk_ratio_max": 0.90,
        "worst_fold_max_drawdown_max": 0.10, "positive_control_return_retention_min": 0.80,
        "nonpositive_control_mean_return_shortfall_max": 0.005,
        "mean_exposure_min": 0.10, "exposure_normalized_return_difference_min": 0.0,
        "cost_to_initial_equity_max": 0.02, "nonzero_exposure_sessions_per_fold_min": 20,
        "risk_state_transitions_per_symbol_min": 3,
        "undefined_ratio_or_insufficient_observations": "INCONCLUSIVE",
        "report_all_scenarios": True,
        "parallel_diagnostics": ["Sharpe", "Sortino", "position_variation", "delay", "regime"],
        "selection": "All three frozen scenarios reported; no synthetic threshold tuning or single-objective selection.",
    },
}


def estimate_volatility(bars, index, *, asof=None):
    """Fail closed for unavailable, stale, nonfinite or zero-dispersion estimates."""
    if type(index) is not int or index < 20 or index >= len(bars):
        return None
    window = bars[index - 20:index + 1]
    if asof is not None and asof != bars[index].get("date"):
        return None
    if any(bar.get("volatility_asof", bar.get("date")) != bar.get("date") for bar in window):
        return None
    if any(type(bar.get("close")) not in (int, float) or not math.isfinite(bar["close"])
           or bar["close"] <= 0 or type(bar.get("volume")) not in (int, float)
           or not math.isfinite(bar["volume"]) or bar["volume"] <= 0 for bar in window):
        return None
    returns = [window[i]["close"] / window[i - 1]["close"] - 1 for i in range(1, 21)]
    if not all(math.isfinite(r) for r in returns):
        return None
    try:
        estimate = stdev(returns) * math.sqrt(252)
    except (OverflowError, ValueError):
        return None
    return estimate if math.isfinite(estimate) and estimate > 1e-12 else None


def risk_targets(bars):
    _validate(bars, None)
    target, state, confirmations = 0.0, "normal", 0
    result = []
    for i, bar in enumerate(bars):
        vol = estimate_volatility(bars, i, asof=bar["date"])
        last_return = bar["close"] / bars[i - 1]["close"] - 1 if i else 0
        reason = "volatility_target"
        if vol is None:
            target, state, confirmations, reason = 0.0, "invalid", 0, "invalid_or_stale_estimate"
        else:
            if i == 20:
                state = "normal"  # Ordinary warmup is not a post-observation risk failure.
            desired = min(SPEC["portfolio_cap"], SPEC["volatility_target"] / vol)
            if abs(last_return) >= SPEC["shock_return"] or vol >= SPEC["shock_volatility"]:
                state, confirmations = "shock", 0
            elif state in ("shock", "recovering", "invalid"):
                if vol < SPEC["recovery_volatility"] and abs(last_return) < SPEC["recovery_return"]:
                    confirmations += 1
                else:
                    confirmations = 0
                state = "recovering" if confirmations >= SPEC["recovery_sessions"] else "shock"
            if state == "shock":
                desired, reason = min(desired, SPEC["shock_weight"]), "shock_hysteresis"
            elif state == "recovering":
                reason = "confirmed_recovery"
            if abs(desired - target) >= SPEC["rebalance_band"]:
                target += max(-SPEC["decrease_bound"], min(SPEC["increase_bound"], desired - target))
            target = max(0.0, min(SPEC["portfolio_cap"], target))
            if state == "recovering" and abs(target - desired) < SPEC["rebalance_band"]:
                state = "normal"
        result.append({"date": bar["date"], "annualized_volatility": vol, "target_weight": target,
                       "state": state, "recovery_confirmations": confirmations, "reason": reason})
    return result


def _state_diagnostics(bars, targets, risk, fixed, first, delay, evaluation_start):
    groups = {state: {"sessions": 0, "session_dates": [], "signal_indices": []}
              for state in ("cash_warmup", "normal", "shock", "recovering", "invalid")}
    assignments = []
    for i, bar in enumerate(bars):
        source = i - delay
        warmup = source < first or (evaluation_start is not None and bars[source]["date"] < evaluation_start)
        state = "cash_warmup" if warmup else targets[source]["state"]
        group = groups[state]
        group["sessions"] += 1
        group["session_dates"].append(bar["date"])
        group["signal_indices"].append(source if source >= 0 else None)
        assignments.append(state)
    for arm, result in (("risk", risk), ("fixed_control", fixed)):
        fills_by_index = {i: [] for i in range(len(bars))}
        for fill in result["adjustment_fills"]:
            fills_by_index[fill["fill_index"]].append(fill)
        for state, group in groups.items():
            indices = [i for i, known_state in enumerate(assignments) if known_state == state]
            returns = [result["daily"][i]["equity"] / (result["daily"][i - 1]["equity"] if i
                       else result["config"]["initial_cash"]) - 1 for i in indices]
            fills = [fill for i in indices for fill in fills_by_index[i]]
            group[arm] = {
                "daily_returns": returns, "sum_daily_returns": sum(returns),
                "compounded_return": math.prod(1 + r for r in returns) - 1 if returns else None,
                "mean_daily_return": sum(returns) / len(returns) if returns else None,
                "mean_exposure": sum(result["daily"][i]["exposure"] for i in indices) / len(indices) if indices else None,
                "total_commission": sum(f["commission"] for f in fills),
                "total_slippage": sum(f["slippage"] for f in fills),
                "total_cost": sum(f["total_cost"] for f in fills),
                "turnover": sum(f["turnover"] for f in fills),
            }
    episodes, start = [], None
    for i, state in enumerate(assignments):
        if state == "shock" and start is None:
            start = i
        elif state == "normal" and start is not None:
            episodes.append({"shock_signal_date": bars[start - delay]["date"],
                             "shock_execution_date": bars[start]["date"],
                             "normal_signal_date": bars[i - delay]["date"],
                             "normal_execution_date": bars[i]["date"],
                             "sessions": i - start, "right_censored": False})
            start = None
    if start is not None:
        episodes.append({"shock_signal_date": bars[start - delay]["date"],
                         "shock_execution_date": bars[start]["date"],
                         "normal_signal_date": None, "normal_execution_date": None,
                         "sessions": len(bars) - 1 - start, "right_censored": True})
    completed = [p["sessions"] for p in episodes if not p["right_censored"]]
    recovery = {"episodes": episodes, "completed_count": len(completed),
                "right_censored_count": sum(p["right_censored"] for p in episodes),
                "mean_completed_sessions": sum(completed) / len(completed) if completed else None,
                "max_completed_sessions": max(completed) if completed else None,
                "basis": "Execution-known shock to first subsequent execution-known normal; censored durations are lower bounds, excluded from completed averages."}
    return groups, recovery


def run_prototype(bars, config=None, *, execution_delay=1, evaluation_start=None):
    """Run supplied bars only. No fetching, persistence, optimization or market claims."""
    targets = risk_targets(bars)
    weights = [point["target_weight"] for point in targets]
    # Fixed control shares the 20-return clock, never the risk estimate's validity gate.
    first = SPEC["lookback"]
    first_valid = next((i for i, point in enumerate(targets) if point["annualized_volatility"] is not None), None)
    control, fixed_weight = [], 0.0
    for i in range(len(bars)):
        if i >= first and SPEC["portfolio_cap"] - fixed_weight >= SPEC["rebalance_band"]:
            fixed_weight += min(SPEC["increase_bound"], SPEC["portfolio_cap"] - fixed_weight)
        control.append(fixed_weight)
    risk = run_backtest(bars, config, target_weights=weights, execution_delay=execution_delay,
                        evaluation_start=evaluation_start)
    fixed = run_backtest(bars, config, target_weights=control, execution_delay=execution_delay,
                         evaluation_start=evaluation_start)
    for engine in (risk, fixed):
        for fill in engine["adjustment_fills"]:
            fill["risk_state"] = targets[fill["signal_index"]]["state"]
            point = engine["daily"][fill["fill_index"]]
            fill["target_weight"] = point["intended_weight"]
            fill["actual_weight"] = point["executed_weight"]
    by_state, recovery = _state_diagnostics(bars, targets, risk, fixed, first, execution_delay, evaluation_start)
    rm, fm = risk["metrics"], fixed["metrics"]
    difference = rm["net_profit"] - fm["net_profit"]
    metrics = {"return_difference_vs_fixed": rm["total_return"] - fm["total_return"],
               "drawdown_difference_vs_fixed": rm["max_drawdown"] - fm["max_drawdown"],
               "average_exposure_difference": rm["average_exposure"] - fm["average_exposure"],
               "incremental_cost": rm["total_cost"] - fm["total_cost"],
               "incremental_turnover": rm["turnover"] - fm["turnover"],
               "upside_capture": rm["net_profit"] / fm["net_profit"] if fm["net_profit"] > 0 else None,
               "positive_control_return_retention": rm["net_return"] / fm["net_return"] if fm["net_return"] > 0 else None,
               "exposure_normalized_return_difference": (rm["exposure_normalized_return"] - fm["exposure_normalized_return"]
                   if rm["exposure_normalized_return"] is not None and fm["exposure_normalized_return"] is not None else None),
               "foregone_profit": max(0.0, -difference),
               "downside_loss_avoided": max(0.0, difference) if fm["net_profit"] < 0 else 0.0,
               "defensive_state_sessions": by_state["shock"]["sessions"] + by_state["recovering"]["sessions"]}
    return {"risk": risk, "fixed_control": fixed, "targets": targets, "comparison": metrics,
            "by_risk_state": by_state, "recovery_lags": recovery,
            "scope": "supplied_bars_only", "first_signal_index": first if first < len(bars) else None,
            "first_valid_estimate_index": first_valid,
            "limitations": ["20-day sample annualized SD assumes sqrt(252) scaling, is backward-looking and lagged.",
                            "Missing/stale/zero dispersion fails closed; no exchange calendar or inferred missing sessions.",
                            "Invalid safety reset bypasses target decrease bound; liquidation remains constrained.",
                            "Fixed control ramps .02/session from the common signal-index-20 warmup clock to .30 independently of volatility validity, shock or hysteresis; evaluation_start still gates both arms identically."]}


def _synthetic_bars(returns):
    bars, previous = [], 10.0
    for i, ret in enumerate(returns):
        close = previous * (1 + ret)
        bars.append({"date": (date(2020, 1, 1) + timedelta(days=i)).isoformat(),
                     "open": previous, "high": max(previous, close) * 1.002,
                     "low": min(previous, close) * .998, "close": close, "volume": 10000000})
        previous = close
    return bars


def verify_prototype():
    """Deterministic synthetic actual-engine checks; JSON-safe and zero market runs."""
    base = [0.003, -0.002] * 35
    scenarios = {"sustained_downside": base + [-.065, .005] * 35,
                 "volatile_rally": base + [.065, -.005] * 35,
                 "whipsaw": base + [.06, -.06] * 35,
                 "shock_then_recovery": base + [-.08] + [.003, -.002] * 40,
                 "zero_dispersion_rally": [.01] * 140}
    findings = {}
    for name, returns in scenarios.items():
        run = run_prototype(_synthetic_bars(returns))
        findings[name] = {**run["comparison"], "risk": run["risk"]["metrics"],
                          "fixed_control": run["fixed_control"]["metrics"],
                          "by_risk_state": run["by_risk_state"], "recovery_lags": run["recovery_lags"]}
    bars = _synthetic_bars(base + [.005, -.003] * 40)
    original = run_prototype(bars)
    changed = [dict(bar) for bar in bars]
    for bar in changed[100:]:
        bar.update(high=bar["high"] * 1.5, low=bar["low"] * .5, close=bar["open"] * 1.1, volume=5)
    perturbed = run_prototype(changed)
    t = 23
    changed_open_session = [dict(bar) for bar in bars]
    changed_open_session[t].update(high=bars[t]["high"] * 2, low=bars[t]["low"] * .5,
                                   close=bars[t]["open"] * 1.5, volume=0)
    adversarial = run_prototype(changed_open_session)
    stress = [dict(bar) for bar in bars]
    stress[40]["open_tradable"] = False
    stress[45].update(open=stress[44]["close"] * 1.11,
                      high=stress[44]["close"] * 1.12)
    stress[50]["volume"] = 0
    stress[55]["volume"] = 100
    stressed = run_prototype(stress, execution_delay=3)
    stale = [dict(bar) for bar in bars]
    stale[60]["volatility_asof"] = stale[59]["date"]
    forced_blocks = {}
    for index in (40, 45, 51, 56):
        forced_blocks[index] = run_backtest(stress, target_weights=[.30] * len(stress),
            execution_delay=3, evaluation_start=stress[index - 3]["date"])
    fills = stressed["risk"]["adjustment_fills"]
    targets = stressed["targets"]
    checks = {
        "suffix_targets_prefix_equal": original["targets"][:100] == perturbed["targets"][:100],
        "suffix_daily_prefix_equal": original["risk"]["daily"][:100] == perturbed["risk"]["daily"][:100],
        "suffix_orders_prefix_equal": [o for o in original["risk"]["orders"] if o["date"] < bars[100]["date"]]
            == [o for o in perturbed["risk"]["orders"] if o["date"] < bars[100]["date"]],
        "same_open_no_final_bar_leak": bool([o for o in original["risk"]["orders"] if o["date"] == bars[t]["date"]])
            and [o for o in original["risk"]["orders"] if o["date"] == bars[t]["date"]]
            == [o for o in adversarial["risk"]["orders"] if o["date"] == bars[t]["date"]],
        "stale_fails_closed": risk_targets(stale)[60]["target_weight"] == 0,
        "missing_estimate_fails_closed": estimate_volatility([{}] * 21, 20) is None,
        "zero_dispersion_fails_closed": estimate_volatility(_synthetic_bars([0.] * 30), 25) is None,
        "delayed_fills": all(f["fill_index"] - f["signal_index"] == 3 for f in stressed["risk"]["adjustment_fills"]),
        "suspension_no_fill": stressed["risk"]["daily"][40]["filled_quantity"] == 0,
        "gap_no_fill": stressed["risk"]["daily"][45]["filled_quantity"] == 0,
        "prior_zero_volume_no_fill": stressed["risk"]["daily"][51]["filled_quantity"] == 0,
        "thin_liquidity_no_fill": stressed["risk"]["daily"][56]["filled_quantity"] == 0,
        "cash_lots_long_only": all(p["cash"] >= 0 and p["quantity"] >= 0 and p["quantity"] % 100 == 0
                                   for p in stressed["risk"]["daily"]),
        "rally_has_opportunity_cost": findings["volatile_rally"]["foregone_profit"] > 0,
        "downside_tradeoff_case": findings["sustained_downside"]["downside_loss_avoided"] > 0,
        "blocked_orders_actually_requested": all(any(o["date"] == stress[index]["date"]
            and o["status"] != "filled" for o in result["orders"]) for index, result in forced_blocks.items()),
        "blocked_orders_retry": all(result["daily"][index + 1]["filled_quantity"] > 0
                                    for index, result in forced_blocks.items()),
        "t1_sales": all(f["quantity"] <= f["sellable_quantity_before"] for f in fills if f["side"] == "sell"),
        "actual_sales_present": any(f["side"] == "sell" for f in fills),
        "buy_budget_bound": all(f["quantity"] * f["fill_price"] + f["commission"]
                                  <= f["adjustment_budget"] + 1e-8 for f in fills if f["side"] == "buy"),
        "reserve_at_buys": all(f["cash_after"] >= .05 * (f["cash_after"] + f["quantity_after"] * f["reference_price"])
                               for f in fills if f["side"] == "buy"),
        "portfolio_cap_at_buys": all(f["quantity_after"] * f["reference_price"]
            <= .30 * (f["cash_after"] + f["quantity_after"] * f["reference_price"])
            for f in fills if f["side"] == "buy"),
        "intended_cap": all(0 <= p["target_weight"] <= .30 for p in targets),
        "increase_bound": all(targets[i]["target_weight"] - targets[i - 1]["target_weight"] <= .02 + 1e-12
                              for i in range(1, len(targets))),
        "non_safety_decrease_bound": all(targets[i - 1]["target_weight"] - targets[i]["target_weight"] <= .10 + 1e-12
            for i in range(1, len(targets)) if targets[i]["state"] != "invalid"),
        "state_partition_complete": all(sum(g["sessions"] for g in f["by_risk_state"].values()) == len(scenarios[name])
                                        for name, f in findings.items()),
        "state_cost_reconciliation": all(abs(sum(g[arm]["total_cost"] for g in f["by_risk_state"].values())
            - f[arm]["total_cost"]) < 1e-8 for f in findings.values() for arm in ("risk", "fixed_control")),
        "state_known_at_execution": all((bars[t]["date"] in original["by_risk_state"][state]["session_dates"])
            == (bars[t]["date"] in adversarial["by_risk_state"][state]["session_dates"])
            for state in original["by_risk_state"]),
        "completed_recovery_measured": findings["shock_then_recovery"]["recovery_lags"]["completed_count"] > 0,
        "unfinished_recovery_censored": findings["volatile_rally"]["recovery_lags"]["right_censored_count"] > 0,
        "zero_dispersion_control_independent": findings["zero_dispersion_rally"]["risk"]["mean_exposure"] == 0
            and findings["zero_dispersion_rally"]["fixed_control"]["mean_exposure"] > 0
            and findings["zero_dispersion_rally"]["foregone_profit"] > 0,
    }
    return {"passed": all(checks.values()), "synthetic_only": True, "market_backtest_count": 0,
            "checks": checks, "findings": findings,
            "interpretation": "Engineering checks only; lower volatility/exposure is not assumed better. Volatile upside and hysteresis can cost participation; no market conclusion."}
