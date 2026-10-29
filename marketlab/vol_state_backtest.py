"""VS-1 volatility-state exposure rule: pure rule, once-only 30-call runner and mechanical gates.

Research prototype only. Bound to the SHA-256 of docs/HYPOTHESIS_VOL_STATE_RANGE_20261026.md; no
parameter, gate or scenario here may differ from that pre-registration, and nothing here claims an edge.
"""
from __future__ import annotations

import hashlib
import json
from datetime import date
from pathlib import Path
from statistics import fmean, pstdev

from .backtest import run_backtest

ROOT = Path(__file__).resolve().parents[1]
DOC_PATH = ROOT / "docs" / "HYPOTHESIS_VOL_STATE_RANGE_20261026.md"
PROTOCOL_SHA256 = "688f39a18df98973607f0276fa876b7dbd14144ee9de8e237545a81a4744c5f3"
HIGH_BOUNDARY = 0.01
LOOKBACK = 20
MAX_HOLDING_DAYS = 400
INITIAL_CASH = 100000.0
WINDOW = ("2018-01-01", "2021-12-31")
FOLDS = ("2019", "2020", "2021")
SYMBOLS = ("sh.510300", "sh.510500")
SCENARIOS = [{"id": "primary", "slippage_bps": 5, "extra_entry_delay_sessions": 0},
             {"id": "cost_stress", "slippage_bps": 10, "extra_entry_delay_sessions": 0},
             {"id": "entry_delay_stress", "slippage_bps": 5, "extra_entry_delay_sessions": 1}]
MAX_CANDIDATE_CELLS, MAX_CONTROL_CALLS = 18, 12
MAX_BACKTESTS = MAX_CANDIDATE_CELLS + MAX_CONTROL_CALLS
KINDS = ("candidate", "buy_hold", "channel")
CHANNEL_CONFIG_PATH = ROOT / "config" / "backtest_baseline.json"


def sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def verify_protocol(path=None, expected=PROTOCOL_SHA256) -> str:
    """Refuse any run unless the hypothesis document is byte-identical to the registered one."""
    actual = sha256_bytes(Path(path or DOC_PATH).read_bytes())
    if actual != expected:
        raise ValueError(f"protocol hash mismatch: {actual} != {expected}")
    return actual


def check_window(bars) -> None:
    """P4: no bar outside the 2018 warm-up plus 2019-2021 development window may be used."""
    for bar in bars:
        if not WINDOW[0] <= bar["date"] <= WINDOW[1]:
            raise ValueError(f"bar {bar['date']} outside permitted window {WINDOW[0]}..{WINDOW[1]}")


def _fold_start(evaluation_start) -> str:
    if (type(evaluation_start) is not str or evaluation_start not in {f"{y}-01-01" for y in FOLDS}):
        raise ValueError("evaluation_start must be one of the three development fold starts 2019/2020/2021-01-01")
    return evaluation_start


def is_high(volatility: float) -> bool:
    return volatility >= HIGH_BOUNDARY


def volatility_states(bars) -> list:
    """State at close i from closes up to i only; None until 21 closes (20 returns) exist."""
    closes = [bar["close"] for bar in bars]
    states = []
    for i in range(len(closes)):
        if i < LOOKBACK:
            states.append(None)
            continue
        returns = [closes[k] / closes[k - 1] - 1 for k in range(i - LOOKBACK + 1, i + 1)]
        volatility = pstdev(returns)
        states.append({"volatility": volatility, "high": is_high(volatility)})
    return states


def signals(bars):
    """Close-time decision flags: entry when LOW, exit when HIGH; no hysteresis, no other input."""
    states = volatility_states(bars)
    entry = [s is not None and not s["high"] for s in states]
    exit_ = [s is not None and s["high"] for s in states]
    return entry, exit_


def causality_check(bars, signal_fn=signals) -> bool:
    """P2: truncating future bars must not change any earlier flag."""
    full_entry, full_exit = signal_fn(bars)
    n = len(bars)
    cuts = sorted(set(list(range(1, min(n, 45))) + list(range(45, n, 7)) + [n - 1]))
    for cut in cuts:
        entry, exit_ = signal_fn(bars[:cut])
        if list(entry) != list(full_entry[:cut]) or list(exit_) != list(full_exit[:cut]):
            raise ValueError(f"prefix causality violated at cut {cut}")
    return True


def _scenario(scenario) -> dict:
    if scenario not in SCENARIOS:
        raise ValueError("scenario must exactly match one frozen cost/delay contract")
    return scenario


def _fold_bars(bars, evaluation_start):
    check_window(bars)
    _fold_start(evaluation_start)
    fold_bars = [b for b in bars if b["date"] <= evaluation_start[:4] + "-12-31"]
    if len(fold_bars) > 1200:
        raise ValueError("at most 1200 supplied daily bars supported")
    return fold_bars


def run_cell(bars, scenario, evaluation_start) -> dict:
    """One candidate engine call; the delay scenario shifts entry signals only."""
    scenario = _scenario(scenario)
    fold_bars = _fold_bars(bars, evaluation_start)
    entry, exit_ = signals(fold_bars)
    # As in the frozen family contract, only in-fold decisions exist before the delay shift (2018 never trades).
    entry = [flag and bar["date"] >= evaluation_start for flag, bar in zip(entry, fold_bars)]
    delay = scenario["extra_entry_delay_sessions"]
    scheduled = [entry[i - delay] if i >= delay else False for i in range(len(fold_bars))]
    result = run_backtest(fold_bars, {"max_holding_days": MAX_HOLDING_DAYS,
                                      "slippage_bps": float(scenario["slippage_bps"])},
                          evaluation_start=evaluation_start, entry_signals=scheduled, exit_signals=exit_)
    states = volatility_states(fold_bars)
    result["adapter"] = {
        "rule": "VS-1", "scenario": dict(scenario),
        "entry_flag_dates": [b["date"] for b, f in zip(fold_bars, entry) if f],
        "scheduled_entry_dates": [b["date"] for b, f in zip(fold_bars, scheduled) if f],
        "exit_flag_dates": [b["date"] for b, f in zip(fold_bars, exit_) if f],
        "state_flips": sum(1 for a, b in zip(states[evaluation_index(fold_bars, evaluation_start):],
                                             states[evaluation_index(fold_bars, evaluation_start) + 1:])
                           if a is not None and b is not None and a["high"] != b["high"])}
    return result


def evaluation_index(fold_bars, evaluation_start) -> int:
    return next(i for i, b in enumerate(fold_bars) if b["date"] >= evaluation_start)


def run_buy_hold(bars, evaluation_start) -> dict:
    """Control (a): enter at the first executable open of the fold, hold to the forced close."""
    fold_bars = _fold_bars(bars, evaluation_start)
    n = len(fold_bars)
    return run_backtest(fold_bars, {"max_holding_days": MAX_HOLDING_DAYS, "slippage_bps": 5.0},
                        evaluation_start=evaluation_start, entry_signals=[True] * n, exit_signals=[False] * n)


def run_channel(bars, evaluation_start) -> dict:
    """Control (b): the frozen 20/10/20 breakout baseline with its baseline config, primary costs."""
    fold_bars = _fold_bars(bars, evaluation_start)
    config = json.loads(CHANNEL_CONFIG_PATH.read_bytes())
    return run_backtest(fold_bars, config, evaluation_start=evaluation_start)


def fold_metrics(run, symbol, year) -> dict:
    start, end = year + "-01-01", year + "-12-31"
    equity = [r["equity"] for r in run["equity"] if start <= r["date"] <= end]
    trades = run["trades"]
    metrics = run["metrics"]
    if len(equity) < 3 or metrics["open_quantity"] != 0:
        raise ValueError("complete closed fold with observed equity required")
    return {"symbol": symbol, "fold": year, "validation_window": [start, end],
            "price_return": equity[-1] / INITIAL_CASH - 1, "max_drawdown": metrics["max_drawdown"],
            "round_trips": len(trades), "total_cost": metrics["total_cost"],
            "total_commission": metrics["total_commission"], "total_slippage": metrics["total_slippage"],
            "gross_turnover": sum(t["quantity"] * (t["entry_reference_price"] + t["exit_reference_price"])
                                  for t in trades) / INITIAL_CASH,
            "days_in_market": sum(t["holding_days"] for t in trades),
            "equity_observations": len(equity), "return_basis": "price_only",
            "engine_benchmark_price_return": metrics["benchmark"]["price_return"]}


def precheck_run(run, symbol, year) -> list:
    """P1 accounting identity/price-only basis, P3 closed-trade reconciliation; empty list = clean."""
    from .optimization_evaluation import validate_accounting_basis, _trade
    start, end = year + "-01-01", year + "-12-31"
    failures, metrics = [], run["metrics"]
    try:
        validate_accounting_basis(metrics)
    except ValueError as exc:
        failures.append(f"P1 {symbol} {year}: {exc}")
    try:
        for trade in run["trades"]:
            _trade(trade, start, end)
        reconciled = sum(t["net_profit"] for t in run["trades"])
        if abs(reconciled - metrics["net_profit"]) > 1e-6:
            raise ValueError(f"closed-trade net profit {reconciled} != fold net profit {metrics['net_profit']}")
    except (ValueError, KeyError) as exc:
        failures.append(f"P3 {symbol} {year}: {exc}")
    return failures


def range_by_state(bars, year) -> dict:
    """Gate E statistic: mean (high-low)/previous close of the session, grouped by prior-close state."""
    states = volatility_states(bars)
    groups = {True: [], False: []}
    for i in range(1, len(bars)):
        if bars[i]["date"].startswith(year) and states[i - 1] is not None:
            groups[states[i - 1]["high"]].append((bars[i]["high"] - bars[i]["low"]) / bars[i - 1]["close"])
    return {"high_count": len(groups[True]), "low_count": len(groups[False]),
            "high_mean": fmean(groups[True]) if groups[True] else None,
            "low_mean": fmean(groups[False]) if groups[False] else None}


def high_state_share(bars, year) -> dict:
    """Diagnostic: share of fold sessions whose own close-state is HIGH (defined sessions only)."""
    states = volatility_states(bars)
    flags = [s["high"] for b, s in zip(bars, states) if b["date"].startswith(year) and s is not None]
    return {"sessions": len(flags), "high_sessions": sum(flags), "share": sum(flags) / len(flags) if flags else None}


def cell_plan(strategy_id: str = "vs1") -> list:
    plan = [{"kind": "candidate", "scenario": s["id"], "symbol": sym, "fold": year,
             "effect_key": f"{strategy_id}:candidate:{s['id']}:{sym}:{year}"}
            for s in SCENARIOS for sym in SYMBOLS for year in FOLDS]
    for kind in ("buy_hold", "channel"):
        plan += [{"kind": kind, "scenario": "primary", "symbol": sym, "fold": year,
                  "effect_key": f"{strategy_id}:{kind}:primary:{sym}:{year}"}
                 for sym in SYMBOLS for year in FOLDS]
    return plan


def execute_plan(plan, runner, run_one) -> list:
    """Refuse before any engine call unless the plan is exactly the 18 + 12 granted calls."""
    kinds = [p["kind"] for p in plan]
    keys = [p["effect_key"] for p in plan]
    if (len(plan) != MAX_BACKTESTS or kinds.count("candidate") != MAX_CANDIDATE_CELLS
            or len(plan) - kinds.count("candidate") != MAX_CONTROL_CALLS or len(set(keys)) != len(keys)
            or any(k not in KINDS for k in kinds)):
        raise ValueError(f"budget refused: exactly {MAX_CANDIDATE_CELLS} candidate cells + "
                         f"{MAX_CONTROL_CALLS} control calls (unique) required, got {len(plan)}")
    return [runner(p["effect_key"], lambda p=p: run_one(p)) for p in plan]


def _summaries(cells) -> dict:
    out = {}
    for s in SCENARIOS:
        rows = [c for c in cells if c["scenario"] == s["id"]]
        by_symbol = {sym: sum(c["metrics"]["round_trips"] for c in rows if c["symbol"] == sym) for sym in SYMBOLS}
        out[s["id"]] = {
            "cells": len(rows), "mean_fold_return": fmean(c["metrics"]["price_return"] for c in rows),
            "worst_fold_drawdown": max(c["metrics"]["max_drawdown"] for c in rows),
            "minimum_fold_round_trips": min(c["metrics"]["round_trips"] for c in rows),
            "round_trips_by_symbol": by_symbol,
            "max_cell_total_cost": max(c["metrics"]["total_cost"] for c in rows),
            "cost_whipsaw_cells": [f"{c['symbol']}:{c['fold']}" for c in rows if c["metrics"]["round_trips"] > 24]}
    return out


def _symbol_stats(rows, symbol):
    own = [c["metrics"] for c in rows if c["symbol"] == symbol]
    return {"mean_return": fmean(m["price_return"] for m in own), "worst_dd": max(m["max_drawdown"] for m in own),
            "dd_by_fold": {c["fold"]: c["metrics"]["max_drawdown"] for c in rows if c["symbol"] == symbol}}


def evaluate(cells, controls, mechanism, prechecks) -> dict:
    """Mechanical gates A-E and the fixed precedence of the pre-registration."""
    scenarios = _summaries(cells)
    gates, reasons = {}, []

    def gate(name, passed, detail):
        gates[name] = {"passed": bool(passed), "detail": detail}
        if not passed:
            reasons.append(f"{name}: {detail}")

    primary = [c for c in cells if c["scenario"] == "primary"]
    hold = {s: _symbol_stats(controls["buy_hold"], s) for s in SYMBOLS}
    chan = {s: _symbol_stats(controls["channel"], s) for s in SYMBOLS}
    cand = {s: _symbol_stats(primary, s) for s in SYMBOLS}
    gate("A1", all(r["worst_fold_drawdown"] <= 0.10 for r in scenarios.values()),
         {k: r["worst_fold_drawdown"] for k, r in scenarios.items()})
    gate("A2", all(cand[s]["worst_dd"] <= 0.75 * hold[s]["worst_dd"] for s in SYMBOLS),
         {s: {"candidate": cand[s]["worst_dd"], "buy_hold": hold[s]["worst_dd"]} for s in SYMBOLS})
    a3 = {s: sum(cand[s]["dd_by_fold"][f] <= hold[s]["dd_by_fold"][f] for f in FOLDS) for s in SYMBOLS}
    gate("A3", all(v >= 2 for v in a3.values()), {"folds_not_worse_than_buy_hold": a3})
    gate("B", all(r["minimum_fold_round_trips"] >= 1 and all(n >= 3 for n in r["round_trips_by_symbol"].values())
                  for r in scenarios.values()),
         {k: {"min_cell": r["minimum_fold_round_trips"], "by_symbol": r["round_trips_by_symbol"]}
          for k, r in scenarios.items()})
    gate("C1", all(r["mean_fold_return"] > 0 for r in scenarios.values()),
         {k: r["mean_fold_return"] for k, r in scenarios.items()})
    gate("C2", all(c["metrics"]["total_cost"] <= 2000.0 for c in primary),
         {"max_primary_cell_cost": max(c["metrics"]["total_cost"] for c in primary)})
    gate("C3", all(cand[s]["mean_return"] >= hold[s]["mean_return"] - 0.15 for s in SYMBOLS),
         {s: {"candidate": cand[s]["mean_return"], "buy_hold": hold[s]["mean_return"]} for s in SYMBOLS})

    def ratio(stat):
        return stat["mean_return"] / stat["worst_dd"] if stat["worst_dd"] > 0 else None

    d_detail, d_ok = {}, True
    for s in SYMBOLS:
        r_c, r_h, r_k = ratio(cand[s]), ratio(hold[s]), ratio(chan[s])
        d_detail[s] = {"candidate_R": r_c, "buy_hold_R": r_h, "channel_R": r_k}
        if None in (r_c, r_h, r_k) or not (r_c > r_h and r_c > r_k):
            d_ok = False
    gate("D", d_ok, d_detail)
    defined, nonpositive, e_detail = 0, 0, {}
    for key, m in sorted(mechanism.items()):
        if m["high_count"] >= 10 and m["low_count"] >= 10 and m["high_mean"] is not None and m["low_mean"] is not None:
            diff = m["high_mean"] - m["low_mean"]
            defined += 1
            nonpositive += diff <= 0
            e_detail[key] = diff
        else:
            e_detail[key] = None
    gate("E", defined >= 4 and nonpositive < 2,
         {"defined_cells": defined, "nonpositive_cells": nonpositive, "difference_high_minus_low": e_detail})

    failed = lambda *names: any(not gates[n]["passed"] for n in names)
    if prechecks:
        status, reasons = "INVALID", list(prechecks) + reasons
    elif failed("A1", "A2", "A3"):
        status = "REJECTED"
    elif failed("B", "E"):
        status = "INCONCLUSIVE"
    elif failed("C1", "C2", "C3"):
        status = "REJECTED"
    elif failed("D"):
        status = "NOT_BETTER_THAN_BENCHMARK"
    else:
        status = "DEVELOPMENT_SUPPORT"
    return {"status": status, "reasons": reasons, "gates": gates, "scenarios": scenarios,
            "precedence": "INVALID > REJECTED(A) > INCONCLUSIVE(B,E) > REJECTED(C) > NOT_BETTER_THAN_BENCHMARK(D) > DEVELOPMENT_SUPPORT",
            "max_auto_status": "DEVELOPMENT_SUPPORT", "independent_validation": False,
            "winner_claim_permitted": False, "protocol_sha256": PROTOCOL_SHA256}
