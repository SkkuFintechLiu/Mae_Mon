"""Frozen, price-only signal hypotheses; no fills, returns, or market-data access."""
from __future__ import annotations

from datetime import date, timedelta
import math


SPECS = [
    {"name": "breakout_retest_reclaim", "parameters": {"breakout_closes": 20,
     "touch_ceiling_ratio": 1.005, "reclaim_sessions": 5},
     "execution": "next_open", "exit_lookback": 10, "max_holding_days": 20},
    {"name": "range_downside_reclaim", "parameters": {"regime_sessions": 60,
     "maximum_abs_prior_return": 0.05, "downside_closes": 20, "reclaim_sessions": 3},
     "execution": "next_open", "exit_lookback": 10, "max_holding_days": 20},
    {"name": "momentum_hysteresis", "parameters": {"return_sessions": 60,
     "entry_return_above": 0.05, "consecutive_closes": 3, "rearm_return_at_most": 0.0},
     "execution": "next_open", "exit_lookback": 10, "max_holding_days": 20},
]
_NAMES = frozenset(spec["name"] for spec in SPECS)


def _validate(bars: list[dict]) -> None:
    if not isinstance(bars, list) or len(bars) > 1200:
        raise ValueError("bars must be a list of at most 1200 daily OHLC observations")
    previous = ""
    for bar in bars:
        if not isinstance(bar, dict) or not {"date", "open", "high", "low", "close"} <= bar.keys():
            raise ValueError("each bar needs date/open/high/low/close")
        day = bar["date"]
        try:
            if not isinstance(day, str) or date.fromisoformat(day).isoformat() != day or day <= previous:
                raise ValueError
        except ValueError as exc:
            raise ValueError("bar dates must be unique, ascending ISO YYYY-MM-DD") from exc
        previous = day
        if any(type(bar[key]) not in (int, float) or not math.isfinite(bar[key]) or bar[key] <= 0
               for key in ("open", "high", "low", "close")):
            raise ValueError("OHLC prices must be finite and positive")
        if not bar["low"] <= min(bar["open"], bar["close"]) <= max(bar["open"], bar["close"]) <= bar["high"]:
            raise ValueError("inconsistent OHLC prices")


def signals(bars: list[dict], mechanism: str, *, evaluation_start: str | None = None) -> list[bool]:
    """Compute close-time entries; pre-window bars warm features, not mechanism state."""
    if not isinstance(mechanism, str) or mechanism not in _NAMES:
        raise ValueError("mechanism must be one of the three frozen names; custom parameters are unsupported")
    _validate(bars)
    if evaluation_start is not None:
        try:
            if (not isinstance(evaluation_start, str)
                    or date.fromisoformat(evaluation_start).isoformat() != evaluation_start):
                raise ValueError
        except ValueError as exc:
            raise ValueError("evaluation_start must be ISO YYYY-MM-DD") from exc
    result = [False] * len(bars)
    breakout_index, breakout_level, touched = None, None, False
    range_index, range_level = None, None
    consecutive, armed = 0, True
    for i, bar in enumerate(bars):
        if evaluation_start is not None and bar["date"] < evaluation_start:
            continue
        close = bar["close"]
        if mechanism == "breakout_retest_reclaim":
            if breakout_index is not None and i - breakout_index > 5:
                breakout_index, breakout_level, touched = None, None, False
            if breakout_index is not None:
                if touched and close > breakout_level and close > bars[i - 1]["close"]:
                    result[i] = True
                    breakout_index, breakout_level, touched = None, None, False
                elif bar["low"] <= breakout_level * 1.005 and close >= breakout_level:
                    touched = True
            elif i >= 20 and close > max(previous["close"] for previous in bars[i - 20:i]):
                breakout_index, breakout_level = i, max(previous["close"] for previous in bars[i - 20:i])
                touched = False
        elif mechanism == "range_downside_reclaim":
            if i < 60:
                continue
            current_return = close / bars[i - 60]["close"] - 1
            if range_index is not None:
                if i - range_index > 3 or abs(current_return) > 0.05:
                    range_index, range_level = None, None
                elif close > range_level and close > bars[i - 1]["close"]:
                    result[i] = True
                    range_index, range_level = None, None
            if range_index is None and i >= 61:
                prior_return = bars[i - 1]["close"] / bars[i - 61]["close"] - 1
                if abs(prior_return) <= 0.05:
                    level = min(previous["close"] for previous in bars[i - 20:i])
                    if close < level:
                        range_index, range_level = i, level
        else:
            if i < 60:
                continue
            trailing_return = close / bars[i - 60]["close"] - 1
            if trailing_return <= 0:
                consecutive, armed = 0, True
            elif trailing_return > 0.05:
                consecutive += 1
                if armed and consecutive >= 3:
                    result[i], armed = True, False
            else:
                consecutive = 0
    return result


def verify_causality() -> dict:
    """Execute all three pure signal paths on generated prices, never performance data."""
    cases = {
        "breakout_retest_reclaim": [100.0] * 65 + [102.0, 100.4, 103.0, 103.0],
        "range_downside_reclaim": [100.0] * 70 + [98.0, 100.2, 100.2],
        "momentum_hysteresis": [100.0] * 70 + [106.0] * 4 + [100.0] + [107.0] * 4,
    }
    receipt = {}
    for name, closes in cases.items():
        bars = [{"date": (date(2018, 1, 1) + timedelta(days=i)).isoformat(),
                 "open": close, "high": close + 1, "low": close - 1, "close": close}
                for i, close in enumerate(closes)]
        baseline = signals(bars, name)
        future = [{"date": (date(2018, 1, 1) + timedelta(days=len(bars) + i)).isoformat(),
                   "open": 200.0 + i, "high": 201.0 + i, "low": 199.0 + i,
                   "close": 200.0 + i} for i in range(4)]
        events = [i for i, entry in enumerate(baseline) if entry]
        if not events or signals(bars + future, name)[:len(bars)] != baseline:
            raise AssertionError("nonempty causal prefix verification failed: " + name)
        receipt[name] = {"signal_indices": events, "prefix_invariant": True}
    invalid = ([{"date": "2018-01-01", "open": 1, "high": 1, "low": 1, "close": math.inf}],
               [{"date": "2018-01-01", "open": 1, "high": 1, "low": 1, "close": 1}] * 2,
               [{"date": "2018-01-01", "open": 1, "high": 1, "low": 1, "close": 1}] * 1201)
    for candidate in invalid:
        try:
            signals(candidate, SPECS[0]["name"])
        except ValueError:
            continue
        raise AssertionError("invalid signal input was accepted")
    for mechanism in ("unregistered", {"name": SPECS[0]["name"], "reclaim_sessions": 10}):
        try:
            signals([], mechanism)
        except ValueError:
            continue
        raise AssertionError("unfrozen mechanism/parameters were accepted")
    warmup = [{"date": (date(2018, 1, 1) + timedelta(days=i)).isoformat(),
               "open": close, "high": close + 1, "low": close - 1, "close": close}
              for i, close in enumerate([100.0] * 60 + [106.0] * 10)]
    start = warmup[67]["date"]
    restarted = signals(warmup, "momentum_hysteresis", evaluation_start=start)
    if ([i for i, active in enumerate(restarted) if active] != [69]
            or any(restarted[:67]) or [i for i, active in enumerate(
                signals(warmup, "momentum_hysteresis")) if active] != [62]):
        raise AssertionError("warmup history improperly advanced fold mechanism state")
    try:
        signals(warmup, "momentum_hysteresis", evaluation_start="2018-02-30")
    except ValueError:
        pass
    else:
        raise AssertionError("invalid evaluation_start was accepted")
    return {"status": "passed", "synthetic_only": True, "market_performance_evaluated": False,
            "cases": receipt, "fold_start_reset": {"mechanism": "momentum_hysteresis",
            "evaluation_start": start, "signal_indices": [69], "prefix_signal_indices_without_reset": [62]},
            "invalid_inputs_rejected": 6}
