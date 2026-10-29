"""Frozen, opt-in exit adapters; accepts caller-supplied bars only."""
from __future__ import annotations

from datetime import date, timedelta

from .backtest import _validate, run_backtest
from .research_mechanisms import signals


_SCENARIOS = {
    "primary": {"id": "primary", "slippage_bps": 5, "extra_entry_delay_sessions": 0},
    "cost_stress": {"id": "cost_stress", "slippage_bps": 10, "extra_entry_delay_sessions": 0},
    "entry_delay_stress": {"id": "entry_delay_stress", "slippage_bps": 5, "extra_entry_delay_sessions": 1},
}
_POLICIES = ("structure_failure_exit", "signal_anchored_exit_clock")


def run_adapter(bars: list[dict], mechanism: str, scenario: dict, evaluation_start: str) -> dict:
    """Run one preregistered exit on supplied bars, without loading data or changing policy."""
    if mechanism not in _POLICIES or type(mechanism) is not str:
        raise ValueError("unsupported frozen exit mechanism")
    if (type(scenario) is not dict or type(scenario.get("id")) is not str
            or type(scenario.get("slippage_bps")) is not int
            or type(scenario.get("extra_entry_delay_sessions")) is not int
            or scenario != _SCENARIOS.get(scenario["id"])):
        raise ValueError("scenario must exactly match one frozen cost/delay contract")
    _validate(bars, None)
    try:
        if type(evaluation_start) is not str or date.fromisoformat(evaluation_start).isoformat() != evaluation_start:
            raise ValueError
    except ValueError as exc:
        raise ValueError("evaluation_start must be ISO YYYY-MM-DD") from exc
    if len(bars) > 1200:
        raise ValueError("at most 1200 supplied daily bars supported")
    if mechanism == "structure_failure_exit":
        original = [i >= 20 and bar["date"] >= evaluation_start and
                    bar["close"] > max(previous["close"] for previous in bars[i - 20:i])
                    for i, bar in enumerate(bars)]
    else:
        original = signals(bars, "momentum_hysteresis", evaluation_start=evaluation_start)
    delay = scenario["extra_entry_delay_sessions"]
    scheduled = [original[i - delay] if i >= delay else False for i in range(len(bars))]
    origins = [i - delay if active else None for i, active in enumerate(scheduled)]
    result = run_backtest(bars, {"slippage_bps": scenario["slippage_bps"]},
                          evaluation_start=evaluation_start, entry_signals=scheduled,
                          exit_policy=mechanism, original_signal_indices=origins)
    result["adapter"] = {"mechanism": mechanism, "scenario": dict(scenario),
                         "original_entry_signals": [bar["date"] for bar, active in zip(bars, original) if active],
                         "scheduled_entry_signals": [bar["date"] for bar, active in zip(bars, scheduled) if active]}
    return result


def verify_adapters() -> dict:
    """Small synthetic-only executable contract receipt for the research runner."""
    def bars(closes):
        return [{"date": (date(2018, 1, 1) + timedelta(days=i)).isoformat(),
                 "open": close, "close": close, "high": close + 1, "low": close - 1,
                 "volume": 10000} for i, close in enumerate(closes)]

    structure = bars([100.0] * 22 + [102.0] * 12 + [99.0] * 8)
    momentum = bars([100.0] * 65 + [106.0] * 45)
    runs = [run_adapter(structure, "structure_failure_exit", _SCENARIOS["primary"], "2018-01-01"),
            run_adapter(momentum, "signal_anchored_exit_clock", _SCENARIOS["primary"], "2018-01-01"),
            run_adapter(momentum, "signal_anchored_exit_clock", _SCENARIOS["entry_delay_stress"], "2018-01-01")]
    first, second, delayed = (run["trades"] for run in runs)
    if (not first or first[0]["reason"] != "structure_failure" or
            not second or second[0]["reason"] != "signal_anchored_expiry" or
            not delayed or delayed[0]["original_entry_signal_date"] != second[0]["entry_signal_date"]):
        raise AssertionError("synthetic exit/origin checks failed")
    return {"passed": True, "synthetic_only": True, "market_backtest_count": 0,
            "backtest_count": 0, "synthetic_runs": len(runs),
            "checks": ["structure_failure", "anchored_expiry", "unshifted_origin"]}
