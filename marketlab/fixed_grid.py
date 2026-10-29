"""Frozen offline two-ETF baseline comparison; no data acquisition or file I/O."""
from __future__ import annotations

from itertools import product
from math import sqrt
from statistics import stdev

from .backtest import run_backtest

SYMBOLS = ("sh.510300", "sh.510500")
WINDOWS = {"train": ("2018-01-01", "2021-12-31"),
           "validation": ("2023-01-01", "2023-12-31"),
           "test": ("2024-01-01", "2025-12-31")}
GRID = tuple(dict(entry_lookback=entry, exit_lookback=exit_days,
                  max_holding_days=holding)
             for entry, exit_days, holding in product((20, 40), (10, 20), (20, 40)))
BASELINE = GRID[0]


def _sharpe(equity):
    returns = [current / previous - 1 for previous, current in zip(equity, equity[1:])]
    if len(returns) < 2:
        raise ValueError("at least three equity observations required")
    volatility = stdev(returns)
    # Zero-variance Sharpe is undefined, not an infinite performance claim.
    return sqrt(252) * (sum(returns) / len(returns)) / volatility if volatility else None


def _measure(bars, config):
    result = run_backtest(bars, config)
    metrics = result["metrics"]
    daily = [point["equity"] for point in result["equity"]]
    gross_notional = sum(trade["quantity"] * (trade["entry_reference_price"]
                                                  + trade["exit_reference_price"])
                         for trade in result["trades"])
    return {"price_return": metrics["price_return"], "max_drawdown": metrics["max_drawdown"],
            "sharpe": _sharpe(daily), "round_trips": metrics["trade_count"],
            "total_commission": metrics["total_commission"],
            "total_slippage": metrics["total_slippage"], "total_cost": metrics["total_cost"],
            "turnover_ratio_gross_notional_over_mean_equity": gross_notional / (sum(daily) / len(daily)),
            "benchmark_price_return": metrics["benchmark"]["price_return"],
            "equity": result["equity"]}


def _pooled(per_symbol):
    left, right = (per_symbol[symbol]["equity"] for symbol in SYMBOLS)
    if [row["date"] for row in left] != [row["date"] for row in right]:
        raise ValueError("ETF trading dates differ; cannot pool equal-weight daily returns")
    # Independent equal initial accounts; no rebalancing or cross-ETF transfers.
    values = [(a["equity"] + b["equity"]) / 2 for a, b in zip(left, right)]
    peak, drawdown = values[0], 0.0
    for value in values:
        peak = max(peak, value)
        drawdown = max(drawdown, 1 - value / peak)
    return {"price_return": values[-1] / values[0] - 1,
            "sharpe": _sharpe(values), "max_drawdown": drawdown}


def _summary(window_bars, config):
    measured = {symbol: _measure(window_bars[symbol], config) for symbol in SYMBOLS}
    return {"pooled": _pooled(measured),
            "per_symbol": {symbol: {key: value for key, value in measured[symbol].items() if key != "equity"}
                           for symbol in SYMBOLS}}


def _test_summary(bars, config):
    metric = _measure(bars, config)
    return {"sh.510300": {key: value for key, value in metric.items() if key != "equity"},
            "sh.510500": {"status": "excluded_due_unresolved_adjustment"}}


def _preflight(bars_by_symbol, authorization, consent):
    """Check frozen scope; caller audits original bytes and corporate actions."""
    if (not isinstance(authorization, dict) or authorization.get("optimization") is not True
            or "historical_backtest" not in authorization.get("scope", [])
            or "bounded_parameter_experiment" not in authorization.get("scope", [])
            or authorization.get("network_collection") is not False
            or authorization.get("paper_trading") is not False
            or authorization.get("live_trading") is not False
            or authorization.get("symbols") != list(SYMBOLS)
            or authorization.get("baseline_parameters") != BASELINE
            or authorization.get("parameter_grid") != {"entry_lookback": [20, 40],
                                                        "exit_lookback": [10, 20],
                                                        "max_holding_days": [20, 40]}
            or any(authorization.get(name) != list(window) for name, window in WINDOWS.items())
            or authorization.get("excluded_transition") != ["2022-01-01", "2022-12-31"]
            or authorization.get("parameters_frozen_before_performance_evaluation") is not True
            or "510500 test is quality-blocked" not in authorization.get("selection", "")
            or "excludes 510500" not in authorization.get("data_quality_amendment_before_performance_run", "")):
        raise ValueError("research grant must match preregistered grid and windows")
    if (not isinstance(consent, dict) or consent.get("status") != "granted"
            or consent.get("provider") != "baostock" or consent.get("symbols") != list(SYMBOLS)
            or consent.get("derived_historical_use") is not True
            or "derived_historical_use" not in consent.get("permitted_purposes", [])
            or consent.get("network_collection") is not False):
        raise ValueError("local BaoStock historical-use consent required")
    if (authorization.get("data_start") != "2018-01-01"
            or authorization.get("data_end") != "2025-12-31"
            or consent.get("data_start", "9999") > "2018-01-01"
            or consent.get("data_end", "0000") < "2025-12-31"
            or authorization.get("authorization_id") != consent.get("authorization_id")):
        raise ValueError("research and data grants must cover frozen scope")
    if not isinstance(bars_by_symbol, dict) or set(bars_by_symbol) != set(SYMBOLS):
        raise ValueError("both frozen ETF symbols required")
    window_bars = {}
    for name, (start, end) in WINDOWS.items():
        window_bars[name] = {}
        for symbol in (SYMBOLS if name != "test" else ("sh.510300",)):
            rows = bars_by_symbol[symbol]
            if not isinstance(rows, list):
                raise ValueError("bars must be lists")
            selected = [bar for bar in rows if start <= bar["date"] <= end]
            if len(selected) < 43:
                raise ValueError(f"{symbol} {name} has fewer than 43 sessions")
            window_bars[name][symbol] = selected
    return window_bars


def evaluate_baseline(bars_by_symbol: dict[str, list[dict]], *, authorization: dict,
                      consent: dict) -> dict:
    """Stage B: evaluate only the frozen baseline, before any grid candidate."""
    windows = _preflight(bars_by_symbol, authorization, consent)
    return {"baseline": BASELINE, "windows": WINDOWS,
            "excluded_transition": ["2022-01-01", "2022-12-31"],
            "train": _summary(windows["train"], BASELINE),
            "validation": _summary(windows["validation"], BASELINE),
            "test": _test_summary(windows["test"]["sh.510300"], BASELINE),
            "return_basis": "price_only", "licensed_performance_claim": False}


def evaluate_fixed_grid(bars_by_symbol: dict[str, list[dict]], *, authorization: dict,
                        consent: dict) -> dict:
    """Stage C: rank eight candidates using validation, then open 510300 test."""
    window_bars = _preflight(bars_by_symbol, authorization, consent)
    # Cold-start each account/window. Training is descriptive, not a selection gate.
    candidates = [{"config": config, "train": _summary(window_bars["train"], config),
                   "validation": _summary(window_bars["validation"], config)} for config in GRID]
    def sort_key(candidate):
        pooled = candidate["validation"]["pooled"]
        sharpe = pooled["sharpe"]
        return (sharpe if sharpe is not None else float("-inf"), -pooled["max_drawdown"],
                *(-candidate["config"][key] for key in BASELINE))
    selected = max(candidates, key=sort_key)["config"]
    # Test is not touched until selection freezes; duplicate baseline is evaluated once.
    baseline_test = _test_summary(window_bars["test"]["sh.510300"], BASELINE)
    winner_test = baseline_test if selected == BASELINE else _test_summary(window_bars["test"]["sh.510300"], selected)
    base, winner = baseline_test["sh.510300"], winner_test["sh.510300"]
    failed = []
    if winner["price_return"] < base["price_return"]:
        failed.append("selected test net price return below baseline")
    if winner["sharpe"] is None or base["sharpe"] is None or winner["sharpe"] < base["sharpe"]:
        failed.append("selected test Sharpe undefined or below baseline")
    if winner["max_drawdown"] > base["max_drawdown"]:
        failed.append("selected test maximum drawdown worse than baseline")
    if winner["round_trips"] < 3:
        failed.append("sh.510300 fewer than three test round trips")
    return {"windows": WINDOWS, "excluded_transition": ["2022-01-01", "2022-12-31"],
            "grid": GRID, "baseline": BASELINE, "candidates": candidates, "selected": selected,
            "baseline_test": baseline_test, "selected_test": winner_test,
            "improvement_criteria_passed": not failed, "failure_reasons": failed,
            "return_basis": "price_only", "licensed_performance_claim": False,
            "limitations": ["Local permission is an operator assertion, not independent upstream licence verification.",
                            "Raw-price return excludes distributions; no verified total return.",
                            "No position, signal history or cash transfers across windows; 2022 omitted entirely.",
                            "No complete exchange calendar, actual fills or source independence evidence."]}
