"""Synthetic-only frozen exit adapter and execution timing tests."""
from datetime import date, timedelta
import copy

import pytest

from marketlab.backtest import run_backtest
from marketlab.optimization_adapters import run_adapter, verify_adapters


PRIMARY = {"id": "primary", "slippage_bps": 5, "extra_entry_delay_sessions": 0}
DELAY = {"id": "entry_delay_stress", "slippage_bps": 5, "extra_entry_delay_sessions": 1}


def bars(closes):
    return [{"date": (date(2020, 1, 1) + timedelta(days=i)).isoformat(),
             "open": close, "close": close, "high": close + 1, "low": close - 1,
             "volume": 10000} for i, close in enumerate(closes)]


def test_structure_frozen_support_and_next_open_gap_retries_without_time_exit():
    rows = bars([100.] * 22 + [102.] * 32 + [99.5] * 6)
    rows[23:54] = [{**row, "low": 99.} for row in rows[23:54]]
    rows[55].update(open=120., high=121., low=99.)  # 10%-proxy blocks first exit open
    output = run_adapter(rows, "structure_failure_exit", PRIMARY, rows[0]["date"])
    item = output["trades"][0]
    assert item["entry_signal_date"] == item["original_entry_signal_date"] == rows[22]["date"]
    assert item["entry_date"] == rows[23]["date"]
    assert item["exit_signal_date"] == rows[54]["date"]
    assert item["exit_date"] == rows[56]["date"]
    assert item["reason"] == "structure_failure" and item["holding_days"] > 20
    assert output["adapter"]["original_entry_signals"][0] == rows[22]["date"]


def test_structure_frozen_support_ignores_later_high_breakouts():
    rows = bars([100.] * 22 + [102.] * 36)
    output = run_adapter(rows, "structure_failure_exit", PRIMARY, rows[0]["date"])
    item = output["trades"][0]
    assert item["reason"] == "end_of_data" and item["forced_liquidation"]
    assert item["holding_days"] > 20


def test_clock_original_signal_delay_and_anchored_expiry():
    rows = bars([100.] * 65 + [106.] * 45)
    direct = run_adapter(rows, "signal_anchored_exit_clock", PRIMARY, rows[0]["date"])
    delayed = run_adapter(rows, "signal_anchored_exit_clock", DELAY, rows[0]["date"])
    a, b = direct["trades"][0], delayed["trades"][0]
    assert a["entry_signal_date"] == b["original_entry_signal_date"] == rows[67]["date"]
    assert b["entry_signal_date"] == rows[68]["date"]
    assert a["entry_date"] == rows[68]["date"] and b["entry_date"] == rows[69]["date"]
    assert a["exit_signal_date"] == b["exit_signal_date"] == rows[86]["date"]
    assert a["exit_date"] == b["exit_date"] == rows[87]["date"]
    assert a["reason"] == b["reason"] == "signal_anchored_expiry"
    assert delayed["adapter"]["scheduled_entry_signals"][0] == rows[68]["date"]
    assert delayed["adapter"]["original_entry_signals"][0] == rows[67]["date"]


def test_protective_exit_prioritized_and_stale_t_plus_one_cancel():
    rows = bars([100.] * 65 + [106.] * 40)
    rows[75].update(open=104., high=105., low=103., close=104.)
    result = run_adapter(rows, "signal_anchored_exit_clock", PRIMARY, rows[0]["date"])
    assert result["trades"][0]["reason"] == "low_exit"
    assert result["trades"][0]["exit_date"] == rows[76]["date"]
    late = bars([100.] * 100)
    flags = [False] * len(late)
    origins = [None] * len(late)
    flags[86], origins[86] = True, 67  # scheduled fill 87, no T+1-safe exit <= expiry 87
    missed = run_backtest(late, entry_signals=flags,
                          exit_policy="signal_anchored_exit_clock", original_signal_indices=origins)
    assert missed["metrics"]["skipped_entries"] == 1 and not missed["trades"]
    assert missed["metrics"]["open_quantity"] == 0


def test_zero_trade_signal_ledger_and_clock_blocked_exit_retry():
    empty = bars([100.] * 45)
    result = run_adapter(empty, "structure_failure_exit", DELAY, empty[0]["date"])
    assert result["trades"] == []
    assert result["adapter"]["original_entry_signals"] == []
    assert result["adapter"]["scheduled_entry_signals"] == []
    rows = bars([100.] * 65 + [106.] * 45)
    rows[87].update(open=120., high=121., low=105.)
    output = run_adapter(rows, "signal_anchored_exit_clock", PRIMARY, rows[0]["date"])
    item = output["trades"][0]
    assert item["exit_signal_date"] == rows[86]["date"]
    assert item["exit_date"] == rows[88]["date"]
    assert item["reason"] == "signal_anchored_expiry"
    with pytest.raises(ValueError, match="evaluation_start"):
        run_adapter(empty, "structure_failure_exit", PRIMARY, "2020-02-30")
    with pytest.raises(ValueError, match="scenario"):
        run_adapter(empty, "structure_failure_exit", {**PRIMARY, "extra_entry_delay_sessions": False}, empty[0]["date"])


def test_causal_prefix_parity_default_and_reject_unfrozen_contracts():
    rows = bars([100.] * 22 + [102.] * 8 + [99.] * 12 + [102.] * 20)
    original = copy.deepcopy(rows)
    first = run_adapter(rows, "structure_failure_exit", PRIMARY, rows[0]["date"])
    future = bars([175.] * 4)
    for i, row in enumerate(future):
        row["date"] = (date(2020, 1, 1) + timedelta(days=len(rows) + i)).isoformat()
    second = run_adapter(rows + future, "structure_failure_exit", PRIMARY, rows[0]["date"])
    assert first["adapter"]["original_entry_signals"] == [day for day in second["adapter"]["original_entry_signals"] if day <= rows[-1]["date"]]
    assert first["trades"][0] == second["trades"][0]
    assert rows == original
    assert run_backtest(rows) == run_backtest(rows, exit_policy=None, original_signal_indices=None)
    assert all("original_entry_signal_date" not in trade for trade in run_backtest(rows)["trades"])
    with pytest.raises(ValueError, match="unsupported"):
        run_adapter(rows, "unregistered", PRIMARY, rows[0]["date"])
    with pytest.raises(ValueError, match="scenario"):
        run_adapter(rows, "structure_failure_exit", {**PRIMARY, "slippage_bps": 6}, rows[0]["date"])
    with pytest.raises(ValueError, match="indices"):
        run_backtest(rows, entry_signals=[True] * len(rows), exit_policy="structure_failure_exit")
    receipt = verify_adapters()
    assert receipt["passed"] and receipt["synthetic_only"] and receipt["market_backtest_count"] == 0
