"""Independent, long-only rolling z-score exercise on invented prices."""
from statistics import fmean, pstdev

from .backtest import run_backtest
from .nonbreakout_strategy import _synthetic_bars

SOURCE = ("https://github.com/MiniBtMaster/minibt/blob/"
          "835a98cad27f69bfb16d55c64a54b4df215769fc/tutorials/strategies/zscore.py")


def signals(bars):
    entries, exits, trace = [], [], []
    previous = None
    for i, bar in enumerate(bars):
        values = [row["close"] for row in bars[i - 13:i + 1]] if i >= 13 else []
        sd = pstdev(values) if values else 0
        z = (bar["close"] - fmean(values)) / sd if sd else None
        entries.append(z is not None and previous is not None and previous >= -1.8 and z < -1.8)
        exits.append(z is not None and (z >= 0.4 or z < -2.5))
        trace.append(z)
        previous = z
    return entries, exits, trace


def verify():
    bars = _synthetic_bars([100 + i % 2 for i in range(30)] + [99, 99, 101, 101, 101])
    entries, exits, trace = signals(bars)
    result = run_backtest(bars, {"max_holding_days": 200}, entry_signals=entries, exit_signals=exits)
    trades = result["trades"]
    if len(trades) != 1:
        raise ValueError("z-score fixture must produce one closed trade")
    entry = entries.index(True)
    exit_index = next(i for i in range(entry + 1, len(exits)) if exits[i])
    trade = trades[0]
    if (trade["entry_signal_date"] != bars[entry]["date"]
            or trade["entry_date"] != bars[entry + 1]["date"]
            or trade["exit_signal_date"] != bars[exit_index]["date"]
            or trade["exit_date"] != bars[exit_index + 1]["date"]
            or trade["reason"] != "exit_signal" or trade["total_cost"] <= 0):
        raise ValueError("synthetic z-score execution mismatch")
    cut = exit_index + 2
    changed = [dict(bar) for bar in bars]
    for bar in changed[cut:]:
        bar.update(open=100, high=100.5, low=99.5, close=100)
    altered_entries, altered_exits, altered_trace = signals(changed)
    altered = run_backtest(changed, {"max_holding_days": 200}, entry_signals=altered_entries, exit_signals=altered_exits)
    if trace[:cut] != altered_trace[:cut] or result["equity"][:cut] != altered["equity"][:cut] or trade != altered["trades"][0]:
        raise ValueError("future data changed earlier synthetic result")
    return {"passed": True, "source": SOURCE, "synthetic_only": True,
            "checks": ["rolling_zscore_long_entry", "next_open_entry_exit", "fees_and_trade_ledger", "future_path_invariance"],
            "trade_count": len(trades), "market_backtests": 0, "network_calls": 0,
            "limitations": ["Fictional prices only; no evidence of market performance.",
                            "Independent population-SD long-only exercise, not MiniBT parity; short-side behavior excluded."]}
