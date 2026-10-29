"""Fixed nonbreakout trend hypothesis; supplied OHLCV only, no market-data access."""
from __future__ import annotations

from datetime import date
from statistics import pstdev

from .backtest import _validate, run_backtest
from .trade_attribution import _trade


A7 = {
    "role": "A7", "long_only": True, "leverage": False,
    "entry_cash_fraction": 0.50, "lot_size": 100, "t_plus_one": True,
    "trailing_volatility_multiple": 3, "volatility_sessions": 20,
    "holding_limit": "Unlimited only within the bounded supplied horizon; terminal valuation still applies.",
    "risk_limit": "Entry cash commitment including fees, not a continuous exposure ceiling or stop-loss guarantee.",
}
A8 = {
    "role": "A8", "minimum_episodes_per_symbol": 10,
    "criterion": "Net exposure-normalized trend capture and drawdown versus same-cap passive control.",
    "frozen_failure_thresholds": {"minimum_episodes_per_symbol": 10,
                                  "net_exposure_normalized_capture_excess_must_exceed": 0,
                                  "drawdown_excess_must_not_exceed": 0,
                                  "required_scenarios": ["primary", "cost_stress", "entry_delay_stress"]},
    "normalization": "Net price PnL after costs / sum of daily close-marked held notional; zero exposure is inconclusive. Compare strategy and same-cap passive on identical supplied sessions.",
    "insufficient_episodes": "inconclusive, never passed",
    "market_gate_evaluated": False,
    "prototype_status": "Engineering checks and synthetic opportunity costs only; no return improvement claim or market acceptance.",
}
SPEC = {
    "mechanism": "nonbreakout_trend_persistence",
    "hypothesis": "Gradual information diffusion may sustain signed-return direction without a price-level breakout.",
    "falsification": "Reject if costs/whipsaws erase continuation or return sign has no robust persistence.",
    "data": "Caller-supplied single-ETF daily OHLCV; no fetching or real-market verification.",
    "parameters": {"return_sessions": 63, "volatility_sessions": 20, "trailing_multiple": 3},
    "entry": "At close t: close[t]/close[t-63]-1 becomes positive from nonpositive or first available; next supplied open.",
    "exit": "Negative 63-session return or close <= causal positive-episode peak*(1-3*20-session population daily-return SD); next eligible open. Zero SD disables stop. First trigger locks episode until next positive sign transition; delayed entry cancels if episode invalidates before scheduling.",
    "peak_anchor": "Peak starts at positive sign transition close, not fill; it follows the signal episode independently of fills, costs, delays and volatility sizing. Negative sign clears peak; zero preserves it; next positive transition resets it.",
    "risk_contract": A7, "evaluation_contract": A8,
    "paired_control": "Separate fixed-passive engine arm, same 50% cash cap/fees/lots/terminal valuation. Both arms use primary 5bps, cost_stress 10bps, or entry_delay_stress 5bps plus one extra entry session. Passive starts after warmup/evaluation, retries blocked entries, and has no directional exits; not matched realized exposure.",
    "costs": {"commission_rate": 0.0003, "min_commission": 5.0, "slippage_bps_per_side": 5.0, "etf_stamp_duty": 0},
    "execution_limits": "Engine +/-10% prior-close open proxy; cancelled blocked entries, retried exits; terminal close is valuation, not executable next-open evidence. Supplied bars cannot prove complete sessions.",
}
_SCENARIOS = {"primary": (5.0, 0), "cost_stress": (10.0, 0), "entry_delay_stress": (5.0, 1)}


def run_prototype(bars: list[dict], evaluation_start: str | None = None,
                  scenario: str = "primary") -> dict:
    """One frozen direction rule and three fixed execution scenarios; no sizing-module dependency."""
    _validate(bars, None)
    if len(bars) >= 1000000:
        raise ValueError("prototype supports fewer than 1000000 supplied sessions")
    if type(scenario) is not str or scenario not in _SCENARIOS:
        raise ValueError("scenario must be primary, cost_stress or entry_delay_stress")
    if evaluation_start is not None:
        try:
            if type(evaluation_start) is not str or date.fromisoformat(evaluation_start).isoformat() != evaluation_start:
                raise ValueError
        except ValueError as exc:
            raise ValueError("evaluation_start must be ISO YYYY-MM-DD") from exc
    slippage, delay = _SCENARIOS[scenario]
    entries, exits, trace = [], [], []
    previous, peak, locked = None, None, True
    for i, bar in enumerate(bars):
        signed = bar["close"] / bars[i - 63]["close"] - 1 if i >= 63 else None
        sd = pstdev(bars[j]["close"] / bars[j - 1]["close"] - 1
                    for j in range(i - 19, i + 1)) if i >= 20 else None
        transition = signed is not None and signed > 0 and (previous is None or previous <= 0)
        if signed is not None and signed > 0:
            peak = bar["close"] if transition else max(peak, bar["close"])
        elif signed is not None and signed < 0:
            peak = None
        stop = peak * (1 - 3 * sd) if peak is not None and sd is not None and sd > 0 else None
        if transition:
            locked = False
        entry = bool(transition and (evaluation_start is None or bar["date"] >= evaluation_start))
        negative = signed is not None and signed < 0
        trailing = stop is not None and bar["close"] <= stop
        exit_event = bool(not locked and (negative or trailing))
        if exit_event:
            locked = True
        entries.append(entry)
        exits.append(exit_event)
        trace.append({"date": bar["date"], "signed_return_63": signed, "daily_return_sd_20": sd,
                      "episode_peak_close": peak, "trailing_close_threshold": stop,
                      "positive_sign_transition": transition, "entry_signal": entry,
                      "negative_return_exit": negative, "trailing_close_exit": trailing,
                      "exit_signal": exits[-1], "episode_locked": locked})
        previous = signed
    scheduled = [bool(entries[i - delay] and not trace[i]["episode_locked"]) if i >= delay else False
                 for i in range(len(bars))]
    # shortcut: fixed cap exceeds supported supplied horizon; streaming needs an explicit unlimited policy.
    config = {"reserve_ratio": .50, "entry_lookback": 63,
              "max_holding_days": 1000000, "slippage_bps": slippage}
    result = run_backtest(bars, config, evaluation_start=evaluation_start,
                          entry_signals=scheduled, exit_signals=exits)
    control_origin = next((i for i, bar in enumerate(bars)
                           if i >= 63 and (evaluation_start is None or bar["date"] >= evaluation_start)), len(bars))
    control_entries = [i >= control_origin + delay for i in range(len(bars))]
    control = run_backtest(bars, config, evaluation_start=evaluation_start,
                           entry_signals=control_entries, exit_signals=[False] * len(bars))
    dates = {bar["date"]: i for i, bar in enumerate(bars)}
    for side, arm in (("trend", result), ("fixed_control", control)):
        for i, trade in enumerate(arm["trades"]):
            trade.update(_trade(bars, dates, trade, side, i, bars[0].get("symbol", "supplied"),
                                scenario, bars[-1]["date"]))
        arm["limitations"].append(
            "Per-trade MFE/MAE uses entry-through-pre-exit OHLC plus exit reference price; normal exit-open excludes that session's final range. Labelled terminal close includes terminal range; descriptive, not a signal input.")
    # Discard the engine's automatic unshifted benchmarks; compare the two explicit arms only.
    control["metrics"].pop("benchmark")
    for point, control_point in zip(result["equity"], control["equity"]):
        point["benchmark_equity"] = control_point["equity"]
        control_point.pop("benchmark_equity")
    benchmark = {**control["metrics"], "trades": control["trades"],
                 "eligible_start_date": bars[control_origin + delay + 1]["date"]
                 if control_origin + delay + 1 < len(bars) else None}
    result["metrics"]["benchmark"] = benchmark
    result["fixed_control"] = control
    result["prototype"] = {
        "mechanism": SPEC["mechanism"], "scenario": scenario, "signals": trace,
        "scheduled_entry_signals": scheduled,
        "signal_ledger": [{"original_signal_date": bars[i]["date"],
                           "scheduled_signal_date": bars[i + delay]["date"]
                           if i + delay < len(bars) and scheduled[i + delay] else None}
                          for i, flag in enumerate(entries) if flag],
        "passive_control": {"entry_cash_fraction": .50, "same_costs_lots_and_terminal_convention": True,
                            "extra_entry_delay_sessions": delay, "engine_calls_per_pair": 2,
                            "start": "First post-warmup/evaluation close plus the same scenario delay, then next open. Retry blocked passive entries until filled; no directional exits. Not matched realized exposure."},
        "opportunity_cost": {"passive_minus_strategy_net_profit": benchmark["net_profit"] - result["metrics"]["net_profit"],
                             "scope": "Supplied-path descriptive difference only; synthetic verification is not market evidence.",
                             "return_improvement_claim": False},
    }
    for arm in (result, control):
        arm["limitations"] = [item for item in arm["limitations"] if not item.startswith("Benchmark buys")]
        arm["limitations"].append(
            "Reported passive control is a separate engine arm with matching cash cap, costs and scenario entry delay, not the engine's automatic benchmark; blocked passive entries retry until filled.")
    result["limitations"].extend([
        A7["holding_limit"], SPEC["peak_anchor"], A8["prototype_status"],
        "A7/A8 are research contracts, not accepted performance gates; same cash cap is not matched realized exposure.",
    ])
    return result


def verify_prototype() -> dict:
    """Generated-path checks only; never opens data files or writes a ledger/database."""
    from .nonbreakout_strategy import _synthetic_bars

    bars = _synthetic_bars([100] * 63 + [101, 102, 103, 104, 100, 99, 100, 101])
    primary = run_prototype(bars)
    trade = primary["trades"][0]
    assert trade["entry_signal_date"] == bars[63]["date"]
    assert trade["entry_date"] == bars[64]["date"] and trade["entry_reference_price"] == bars[64]["open"]
    assert trade["exit_signal_date"] == bars[67]["date"] and trade["exit_date"] == bars[68]["date"]
    assert trade["reason"] == "exit_signal" and not trade["forced_liquidation"]
    assert trade["quantity"] % 100 == 0 and trade["total_cost"] > 0 and trade["holding_days"] >= 2
    assert trade["quantity"] * trade["entry_price"] + trade["entry_commission"] <= 50000
    for arm in (primary, primary["fixed_control"]):
        assert arm["trades"]
        assert all({"entry_signal_date", "actual_entry_date", "actual_exit_date", "reason", "total_cost",
                    "mfe_fraction_from_entry_fill", "mae_fraction_from_entry_fill"} <= row.keys()
                   for row in arm["trades"])
    stress = run_prototype(bars, scenario="cost_stress")
    delay = run_prototype(bars, scenario="entry_delay_stress")
    assert stress["metrics"]["total_cost"] > primary["metrics"]["total_cost"]
    assert delay["trades"][0]["entry_date"] == bars[65]["date"]
    assert delay["fixed_control"]["trades"][0]["entry_date"] == bars[65]["date"]
    assert stress["fixed_control"]["config"] == stress["config"]
    assert stress["prototype"]["signals"] == delay["prototype"]["signals"] == primary["prototype"]["signals"]
    changed = [dict(bar) for bar in bars]
    for bar in changed[69:]:
        bar.update(open=120, high=121, low=119, close=120)
    altered = run_prototype(changed)
    assert primary["prototype"]["signals"][:69] == altered["prototype"]["signals"][:69]
    assert primary["equity"][:69] == altered["equity"][:69] and trade == altered["trades"][0]
    long_trend = run_prototype(_synthetic_bars([100] * 63 + [101 + i * .1 for i in range(45)]))
    assert long_trend["trades"][0]["holding_days"] > 20
    assert long_trend["trades"][0]["reason"] == "end_of_data"
    try:
        run_prototype([{**bars[0], "close": float("nan")}])
    except ValueError:
        pass
    else:
        raise AssertionError("invalid bar accepted")
    return {"passed": True, "synthetic_only": True, "market_backtest_count": 0,
            "synthetic_opportunity_costs": {
                result["prototype"]["scenario"]: {
                    "strategy_net_profit": result["metrics"]["net_profit"],
                    "fixed_control_net_profit": result["fixed_control"]["metrics"]["net_profit"],
                    "passive_minus_strategy_net_profit": result["prototype"]["opportunity_cost"]["passive_minus_strategy_net_profit"],
                    "strategy_cost": result["metrics"]["total_cost"],
                    "fixed_control_cost": result["fixed_control"]["metrics"]["total_cost"],
                } for result in (primary, stress, delay)},
            "checks": ["nonempty_entries_exits", "close_known_next_open", "t_plus_one_lots_cost_cash_cap",
                       "causal_suffix_perturbation", "no_twenty_session_cap", "cost_and_delay_stress",
                       "samecap_passive_opportunity_cost_only", "both_arm_signal_fill_exit_cost_mfe_mae_ledgers",
                       "invalid_data_rejected"]}
