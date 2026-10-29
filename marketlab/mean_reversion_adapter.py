"""Three fixed cost/delay scenarios for the frozen supplied-bar reversion prototype."""
from __future__ import annotations

from datetime import date
from statistics import fmean, pstdev

from .backtest import _validate, run_backtest
from .nonbreakout_strategy import SPEC


_SCENARIOS = {
    "primary": {"id": "primary", "slippage_bps": 5, "extra_entry_delay_sessions": 0},
    "cost_stress": {"id": "cost_stress", "slippage_bps": 10, "extra_entry_delay_sessions": 0},
    "entry_delay_stress": {"id": "entry_delay_stress", "slippage_bps": 5, "extra_entry_delay_sessions": 1},
}


def run_scenario(bars: list[dict], scenario: dict, evaluation_start: str) -> dict:
    """Execute exactly one engine call; delay entries only, never exit features or risk rules."""
    if (type(scenario) is not dict or type(scenario.get("id")) is not str
            or type(scenario.get("slippage_bps")) is not int
            or type(scenario.get("extra_entry_delay_sessions")) is not int
            or scenario != _SCENARIOS.get(scenario["id"])):
        raise ValueError("scenario must exactly match one frozen cost/delay contract")
    try:
        if type(evaluation_start) is not str or date.fromisoformat(evaluation_start).isoformat() != evaluation_start:
            raise ValueError
    except ValueError as exc:
        raise ValueError("evaluation_start must be ISO YYYY-MM-DD") from exc
    _validate(bars, None)
    if len(bars) > 1200:
        raise ValueError("at most1200 supplied daily bars supported")
    original, exits, trace = [], [], []
    # Intentionally repeat only pure feature formulas; calling run_prototype would run a second engine.
    for i, bar in enumerate(bars):
        average = fmean(row["close"] for row in bars[i - 20:i]) if i >= 20 else None
        deviation = pstdev(row["close"] for row in bars[i - 20:i]) if i >= 20 else None
        trend = (fmean(row["close"] for row in bars[i - 30:i]) /
                 fmean(row["close"] for row in bars[i - 60:i - 30]) - 1) if i >= 60 else None
        entry = bool(trend is not None and abs(trend) < 0.05 and deviation > 0
                     and bar["close"] <= average - 2 * deviation and bar["date"] >= evaluation_start)
        exit_signal = bool(average is not None and bar["close"] >= average)
        original.append(entry)
        exits.append(exit_signal)
        trace.append({"date": bar["date"], "prior_mean": average, "prior_population_sd": deviation,
                      "segment_mean_change": trend, "entry_signal": entry, "exit_signal": exit_signal})
    delay = scenario["extra_entry_delay_sessions"]
    scheduled = [original[i - delay] if i >= delay else False for i in range(len(bars))]
    result = run_backtest(bars, {"reserve_ratio": 0.70, "max_holding_days": 5,
                               "slippage_bps": float(scenario["slippage_bps"])},
                          evaluation_start=evaluation_start, entry_signals=scheduled,
                          exit_signals=exits, close_stop_fraction=0.03)
    result["adapter"] = {
        "mechanism": SPEC["mechanism"], "scenario": dict(scenario),
        "original_entry_signals": [bar["date"] for bar, active in zip(bars, original) if active],
        "scheduled_entry_signals": [bar["date"] for bar, active in zip(bars, scheduled) if active],
        "signal_ledger": [{"original_signal_date": bars[i]["date"],
                           "scheduled_signal_date": bars[i + delay]["date"] if i + delay < len(bars) else None}
                          for i, active in enumerate(original) if active],
        "close_time_features": trace,
    }
    return result


def verify_scenarios() -> dict:
    """Exercise nonempty generated paths only; no data loading, authorization, or market claims."""
    from .nonbreakout_strategy import _synthetic_bars, run_prototype

    bars = _synthetic_bars([100 + i % 2 for i in range(60)] + [96, 96, 101, 101, 101, 101])
    start = bars[0]["date"]
    primary = run_scenario(bars, _SCENARIOS["primary"], start)
    control = run_prototype(bars, start)
    assert primary["trades"] and primary["metrics"] == control["metrics"]
    assert primary["equity"] == control["equity"] and primary["trades"] == control["trades"]
    assert primary["adapter"]["close_time_features"] == control["prototype"]["signals"]
    stressed = run_scenario(bars, _SCENARIOS["cost_stress"], start)
    assert stressed["metrics"]["total_cost"] > primary["metrics"]["total_cost"]
    delayed = run_scenario(bars, _SCENARIOS["entry_delay_stress"], start)
    assert delayed["trades"] and delayed["trades"][0]["entry_date"] == bars[62]["date"]
    assert delayed["adapter"]["signal_ledger"][0] == {
        "original_signal_date": bars[60]["date"], "scheduled_signal_date": bars[61]["date"]}
    changed = [dict(bar) for bar in bars]
    for bar in changed[64:]:
        bar.update(open=130, close=130, high=131, low=129)
    perturbed = run_scenario(changed, _SCENARIOS["primary"], start)
    assert primary["adapter"]["close_time_features"][:64] == perturbed["adapter"]["close_time_features"][:64]
    assert primary["equity"][:64] == perturbed["equity"][:64]
    capped = _synthetic_bars([100 + i % 2 for i in range(60)] + [96, 96] + [95] * 6)
    cap = run_scenario(capped, _SCENARIOS["primary"], start)["trades"][0]
    assert cap["reason"] == "max_holding_days" and cap["holding_days"] == 5
    blocked = [dict(bar) for bar in bars]
    blocked[63].update(open=80, low=79)
    retry = run_scenario(blocked, _SCENARIOS["primary"], start)["trades"][0]
    assert retry["exit_date"] == bars[64]["date"] and retry["exit_signal_date"] == bars[62]["date"]
    terminal = run_scenario(bars[:63], _SCENARIOS["primary"], start)["trades"][0]
    assert terminal["forced_liquidation"] and terminal["reason"] == "end_of_data"
    assert primary["trades"][0]["holding_days"] >= 2
    return {"passed": True, "synthetic_only": True, "market_backtest_count": 0,
            "synthetic_runs": 8,
            "checks": ["primary_prototype_exact_parity", "nonempty_reversion_signals_and_trades",
                       "adverse_cost_stress", "entry_only_delay_original_origin", "future_prefix_causality",
                       "five_session_cap", "t_plus_one", "gap_exit_retry", "terminal_valuation"]}
