"""Fictional 10/30 SMA crossover exercise; no external code or market inputs.

The cited Qbot example is a research lead, not code copied into this project.
"""
from statistics import fmean

from .backtest import run_backtest
from .nonbreakout_strategy import _synthetic_bars

SOURCE = ("https://github.com/UFund-Me/Qbot/blob/"
          "f0425ae4ae8bd02b79656b8f7039f4cd6874095e/qbot/strategies/sma_cross_strategy_bt.py")


def _signals(bars):
    """Only current and previous fictional closes participate in a crossover."""
    entries, exits, previous, trace = [], [], None, []
    for i, bar in enumerate(bars):
        short = fmean(x["close"] for x in bars[i - 9:i + 1]) if i >= 9 else None
        long = fmean(x["close"] for x in bars[i - 29:i + 1]) if i >= 29 else None
        difference = short - long if long is not None else None
        sign = (difference > 0) - (difference < 0) if difference is not None else 0
        entry = bool(sign > 0 and previous == -1)
        exit_signal = bool(sign < 0 and previous == 1)
        if sign:
            previous = sign
        entries.append(entry)
        exits.append(exit_signal)
        trace.append({"date": bar["date"], "short": short, "long": long,
                      "entry": entry, "exit": exit_signal})
    return entries, exits, trace


def verify():
    """Execute one invented price path and a future-only perturbation."""
    closes = [140 - i for i in range(40)] + [100 + i for i in range(50)] + [149 - i for i in range(50)]
    bars = _synthetic_bars(closes)
    entries, exits, trace = _signals(bars)
    config = {"max_holding_days": 200}
    result = run_backtest(bars, config, entry_signals=entries, exit_signals=exits)
    trades = result["trades"]
    if len(trades) != 1:
        raise ValueError("fixture must produce one nonempty closed trade")
    entry_index = entries.index(True)
    exit_index = exits.index(True, entry_index)
    trade = trades[0]
    if (trade["entry_signal_date"] != bars[entry_index]["date"]
            or trade["entry_date"] != bars[entry_index + 1]["date"]
            or trade["exit_signal_date"] != bars[exit_index]["date"]
            or trade["exit_date"] != bars[exit_index + 1]["date"]
            or trade["reason"] != "exit_signal" or trade["total_cost"] <= 0):
        raise ValueError("synthetic crossover execution mismatch")
    cut = exit_index + 2
    changed = [dict(bar) for bar in bars]
    for bar in changed[cut:]:
        bar.update(open=130, high=130.5, low=129.5, close=130)
    altered_entries, altered_exits, altered_trace = _signals(changed)
    altered = run_backtest(changed, config, entry_signals=altered_entries, exit_signals=altered_exits)
    if (trace[:cut] != altered_trace[:cut] or result["equity"][:cut] != altered["equity"][:cut]
            or trade != altered["trades"][0]):
        raise ValueError("future data changed the earlier synthetic result")
    return {"passed": True, "source": SOURCE, "synthetic_only": True,
            "checks": ["nonempty_10_30_crossover", "long_only", "next_open_entry_exit",
                       "fees_and_trade_ledger", "future_path_invariance"],
            "trade_count": len(trades), "market_backtests": 0, "network_calls": 0,
            "limitations": ["Fictional prices only; not a real-market result.",
                            "Existing ETF engine uses a holding cap, costs and execution proxies; not Qbot parity or a complete A-share financing account."]}


if __name__ == "__main__":
    import json
    print(json.dumps(verify(), ensure_ascii=False, indent=2))
