"""Fixed mean-reversion research prototype; supplied bars only, no data access."""
from __future__ import annotations

from datetime import date, timedelta
from statistics import fmean, pstdev

from .backtest import _validate, run_backtest


SPEC = {
    "mechanism": "nonbreakout_mean_reversion",
    "hypothesis": "In weak-trend regimes, unusually negative close deviations revert toward their trailing mean.",
    "falsification": "Reject if independent authorized future evaluation fails to produce positive net expectancy after costs, or losses concentrate in persistent trends.",
    "data": "Caller-supplied single-ETF daily OHLCV; no fetching, datasets, or real-market runs in verification.",
    "parameters": {"mean_sessions": 20, "population_sd_sessions": 20, "entry_sd": 2,
                   "trend_sessions": 60, "trend_segment_sessions": 30,
                   "max_abs_segment_mean_change": 0.05, "max_holding_sessions": 5,
                   "close_stop_fraction": 0.03, "reserve_ratio": 0.70},
    "entry": "At close t compare close[t] with mean/stdev(close[t-20:t]); require nonzero SD and close <= mean - 2 SD. Require abs(mean(close[t-30:t])/mean(close[t-60:t-30])-1) < 5%. Buy next supplied open.",
    "exit": "Close <= slipped entry price * .97 takes priority; otherwise close >= prior-20 mean; otherwise 5-session cap. Close decisions execute next eligible open, T+1; blocked exits may exceed cap.",
    "risk": "Unleveraged long-only, 100-unit lots; entry cash commitment including fees <=30% of available cash, not a continuous market-value exposure ceiling or guaranteed 3% loss bound.",
    "costs": {"commission_rate": 0.0003, "min_commission": 5.0, "slippage_bps_per_side": 5.0,
              "etf_stamp_duty": 0},
    "execution_limits": "Engine +/-10% prior-close open proxy; cancelled blocked entries, retried exits; terminal close is labelled valuation, not executable next-open evidence. Supplied bars cannot prove a complete trading calendar.",
}


def run_prototype(bars: list[dict], evaluation_start: str | None = None) -> dict:
    """One frozen rule, no parameter search; earlier bars serve only as warm-up."""
    _validate(bars, None)
    if evaluation_start is not None:
        if type(evaluation_start) is not str:
            raise ValueError("evaluation_start must be ISO YYYY-MM-DD")
        try:
            if date.fromisoformat(evaluation_start).isoformat() != evaluation_start:
                raise ValueError
        except ValueError as exc:
            raise ValueError("evaluation_start must be ISO YYYY-MM-DD") from exc
    entries, exits, trace = [], [], []
    for i, bar in enumerate(bars):
        average = fmean(row["close"] for row in bars[i - 20:i]) if i >= 20 else None
        deviation = pstdev(row["close"] for row in bars[i - 20:i]) if i >= 20 else None
        trend = (fmean(row["close"] for row in bars[i - 30:i]) /
                 fmean(row["close"] for row in bars[i - 60:i - 30]) - 1) if i >= 60 else None
        entry = bool(trend is not None and abs(trend) < 0.05 and deviation > 0
                     and bar["close"] <= average - 2 * deviation
                     and (evaluation_start is None or bar["date"] >= evaluation_start))
        exit_signal = bool(average is not None and bar["close"] >= average)
        entries.append(entry)
        exits.append(exit_signal)
        trace.append({"date": bar["date"], "prior_mean": average, "prior_population_sd": deviation,
                      "segment_mean_change": trend, "entry_signal": entry, "exit_signal": exit_signal})
    result = run_backtest(bars, {"reserve_ratio": 0.70, "max_holding_days": 5},
                          evaluation_start=evaluation_start, entry_signals=entries,
                          exit_signals=exits, close_stop_fraction=0.03)
    result["prototype"] = {"mechanism": SPEC["mechanism"], "signals": trace}
    return result


def _synthetic_bars(closes):
    return [{"date": (date(2018, 1, 1) + timedelta(days=i)).isoformat(),
             "open": close, "high": close + 0.5, "low": close - 0.5,
             "close": close, "volume": 10000} for i, close in enumerate(closes)]


def verify_prototype() -> dict:
    """Non-vacuous synthetic mechanism/causality receipt; never opens market data."""
    bars = _synthetic_bars([100 + (i % 2) for i in range(60)] + [96, 96, 101, 101, 101, 101])
    result = run_prototype(bars)
    trade = result["trades"][0] if result["trades"] else None
    assert result["prototype"]["signals"][60]["entry_signal"] and trade
    assert trade["entry_date"] == bars[61]["date"] and trade["entry_reference_price"] == bars[61]["open"]
    assert trade["exit_signal_date"] == bars[62]["date"] and trade["exit_date"] == bars[63]["date"]
    assert trade["reason"] == "exit_signal" and trade["holding_days"] >= 2
    assert trade["quantity"] % 100 == 0 and trade["total_cost"] > 0
    assert trade["quantity"] * trade["entry_price"] + trade["entry_commission"] <= 30000
    changed = [dict(bar) for bar in bars]
    for bar in changed[64:]:
        bar.update(open=130, close=130, high=131, low=129)
    altered = run_prototype(changed)
    assert result["prototype"]["signals"][:64] == altered["prototype"]["signals"][:64]
    assert result["equity"][:64] == altered["equity"][:64]
    assert trade == altered["trades"][0]
    capped = _synthetic_bars([100 + i % 2 for i in range(60)] + [96, 96] + [95] * 6)
    cap_trade = run_prototype(capped)["trades"][0]
    assert cap_trade["reason"] == "max_holding_days" and cap_trade["holding_days"] == 5
    stopped = [dict(bar) for bar in capped]
    stopped[61].update(open=96, close=92, high=96.5, low=91.5)
    stopped[62].update(open=91, close=91, high=91.5, low=90.5)
    stop_trade = run_prototype(stopped)["trades"][0]
    assert stop_trade["reason"] == "close_stop" and stop_trade["holding_days"] == 2
    blocked = [dict(bar) for bar in bars]
    blocked[63].update(open=80, low=79)
    retry = run_prototype(blocked)["trades"][0]
    assert retry["exit_date"] == bars[64]["date"] and retry["exit_signal_date"] == bars[62]["date"]
    terminal = run_prototype(bars[:63])["trades"][0]
    assert terminal["forced_liquidation"] and terminal["reason"] == "end_of_data"
    assert not run_prototype(bars[:62])["trades"]
    try:
        run_prototype([{**bars[0], "close": float("nan")}])
    except ValueError:
        pass
    else:
        raise AssertionError("invalid synthetic bar accepted")
    return {"passed": True, "synthetic_only": True, "market_backtest_count": 0,
            "checks": ["nonempty_mean_reversion_signal_and_trade", "next_open_entry_and_exit",
                       "t_plus_one", "lot_cost_and_entry_budget", "future_perturbation_prefix_causality",
                       "five_session_cap_without_prior_low", "entry_relative_close_stop",
                       "blocked_exit_retry", "terminal_valuation_and_no_final_entry", "invalid_bar_rejected"]}
