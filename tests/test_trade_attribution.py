"""Synthetic matching checks: no backtest call, market-data file, or database."""
from datetime import date, timedelta
import copy
import json
import math

import pytest

from marketlab.trade_attribution import diagnose_pair


def fixtures():
    bars = [{"date": (date(2020, 1, 1) + timedelta(days=i)).isoformat(),
             "open": 10 + i / 10, "close": 10 + i / 10,
             "high": 10.3 + i / 10, "low": 9.7 + i / 10} for i in range(16)]
    return bars


def trade(rows, entry, exit_, quantity=100, *, forced=False, commission=0):
    buy, sell = rows[entry]["open"], rows[exit_]["close" if forced else "open"]
    return {"entry_date": rows[entry]["date"], "entry_signal_date": rows[entry - 1]["date"],
            "entry_reference_price": buy, "entry_price": buy, "entry_commission": commission / 2,
            "entry_slippage": 0, "exit_date": rows[exit_]["date"],
            "exit_signal_date": None if forced else rows[exit_ - 1]["date"],
            "exit_reference_price": sell, "exit_price": sell, "exit_commission": commission / 2,
            "exit_slippage": 0, "quantity": quantity, "forced_liquidation": forced,
            "reason": "end_of_data" if forced else "max_holding_days", "holding_days": exit_ - entry + 1,
            "net_profit": quantity * (sell - buy) - commission, "total_cost": commission}


def cell(rows, trades, *, scenario="primary"):
    profit = sum(item["net_profit"] for item in trades)
    return {"symbol": "sh.510300", "fold": "2020", "scenario": scenario,
            "metrics": {"validation_window": [rows[0]["date"], rows[-1]["date"]],
                        "price_return": profit / 100000, "total_cost": sum(item["total_cost"] for item in trades),
                        "max_drawdown": 0}, "trades": trades}


def test_unique_pair_midpoint_reconciles_and_exit_open_excludes_day_high_low():
    rows = fixtures()
    rows[8]["high"] = 1000  # ordinary exit open: intraday high is not held
    baseline = cell(rows, [trade(rows, 2, 8, 100, commission=2)])
    candidate = cell(rows, [trade(rows, 3, 8, 200, commission=4)])
    originals = copy.deepcopy((rows, baseline, candidate))
    result = diagnose_pair(rows, baseline, candidate)
    component = result["overlap_components"][0]
    assert component["category"] == "both_entry_diff"
    assert component["baseline_ids"] == ["baseline:0"]
    assert component["candidate_ids"] == ["candidate:0"]
    assert component["entry_dates_differ"] and not component["exit_dates_or_phases_differ"]
    assert math.isclose(sum(component["midpoint_decomposition"].values()), component["net_delta"])
    assert result["trades"]["baseline"][0]["mfe_fraction_from_entry_fill"] < 1
    assert result["trades"]["baseline"][0]["mfe_mae_last_observed_date"] == rows[7]["date"]
    assert result["trades"]["candidate"][0]["first_theoretical_open"] == rows[3]["date"]
    assert result["trades"]["candidate"][0]["first_proxy_executable_exit_open"] == rows[8]["date"]
    assert component["common_calendar_price_interval"]["first_date"] == rows[3]["date"]
    assert result["reconciliation"]["net_delta"] == result["reconciliation"]["component_delta"]
    assert result["reconciliation"]["fold_residual_delta"] == pytest.approx(0)
    assert (rows, baseline, candidate) == originals
    json.dumps(result, allow_nan=False)


def test_many_to_many_component_not_forced_pair_and_both_flat_dates():
    rows = fixtures()
    baseline = cell(rows, [trade(rows, 2, 11)])
    candidate = cell(rows, [trade(rows, 3, 7), trade(rows, 7, 10)])
    result = diagnose_pair(rows, baseline, candidate)
    assert len(result["overlap_components"]) == 1
    component = result["overlap_components"][0]
    assert component["category"] == "ambiguous_multi_trade"
    assert component["midpoint_decomposition"] is None and not component["unique_one_to_one"]
    assert len(component["candidate_ids"]) == 2
    assert len(result["trades"]["baseline"][0]["overlaps"]) == 2
    assert result["exposure"]["session_counts"]["both_flat"] > 0
    assert result["reconciliation"]["closed_trade_coverage"] == 3
    assert result["reconciliation"]["component_delta"] == pytest.approx(result["reconciliation"]["net_delta"])


def test_forced_close_includes_exit_bar_and_overlaps_new_entry_same_day():
    rows = fixtures()
    rows[5]["high"] = 25
    rows[5]["low"] = 2
    baseline = cell(rows, [trade(rows, 2, 5, forced=True)])
    candidate = cell(rows, [trade(rows, 5, 9)])
    result = diagnose_pair(rows, baseline, candidate)
    assert result["overlap_components"][0]["category"] == "both_entry_diff"
    assert result["overlap_components"][0]["common_observed_exposure_dates"] == [rows[5]["date"]]
    first = result["trades"]["baseline"][0]
    assert first["exit_execution_phase"] == "close"
    assert first["first_theoretical_exit_open"] is None
    assert first["mfe_mae_last_observed_date"] == rows[5]["date"]
    assert first["mfe_fraction_from_entry_fill"] > 1
    assert first["mae_fraction_from_entry_fill"] < -0.5


def test_exit_proxy_retries_blocked_open_without_using_exit_day_ohlc():
    rows = fixtures()
    rows[7].update(open=13.0, high=13.2, low=10.5)
    baseline_trade = trade(rows, 2, 8)
    baseline_trade["exit_signal_date"] = rows[6]["date"]
    baseline = cell(rows, [baseline_trade])
    candidate = cell(rows, [])
    result = diagnose_pair(rows, baseline, candidate)
    item = result["trades"]["baseline"][0]
    assert item["first_theoretical_exit_open"] == rows[7]["date"]
    assert item["first_proxy_executable_exit_open"] == rows[8]["date"]
    assert item["mfe_mae_last_observed_date"] == rows[7]["date"]


@pytest.mark.parametrize("exit_open", [11.7, 9.7])
def test_exit_open_gap_is_observed_without_exit_day_intraday_extrema(exit_open):
    rows = fixtures()
    rows[8].update(open=exit_open, high=100, low=1)
    baseline = cell(rows, [trade(rows, 2, 8)])
    result = diagnose_pair(rows, baseline, cell(rows, []))
    item = result["trades"]["baseline"][0]
    assert item["mfe_mae_last_observed_date"] == rows[7]["date"]
    assert item["mfe_mae_terminal_execution_date"] == rows[8]["date"]
    if exit_open > rows[7]["high"]:
        assert item["mfe_fraction_from_entry_fill"] == pytest.approx(exit_open / rows[2]["open"] - 1)
    else:
        assert item["mae_fraction_from_entry_fill"] == pytest.approx(exit_open / rows[2]["open"] - 1)
    assert item["reason"] == "max_holding_days" and item["holding_days"] == 7


def test_delayed_signal_preserves_original_origin_and_scheduled_execution():
    rows = fixtures()
    baseline = cell(rows, [trade(rows, 4, 9)], scenario="entry_delay_stress")
    candidate = cell(rows, [trade(rows, 5, 9)], scenario="entry_delay_stress")
    result = diagnose_pair(rows, baseline, candidate)
    item = result["trades"]["baseline"][0]
    assert item["entry_signal_date"] == item["scheduled_entry_signal_date"] == rows[3]["date"]
    assert item["original_entry_signal_date"] == rows[2]["date"]
    assert item["first_original_signal_next_open"] == rows[3]["date"]
    assert item["first_scheduled_signal_next_open"] == item["first_theoretical_open"] == rows[4]["date"]
    assert item["first_original_proxy_executable_open"] == rows[3]["date"]
    assert item["first_scheduled_proxy_executable_open"] == rows[4]["date"]
    assert result["trades"]["candidate"][0]["original_entry_signal_date"] == rows[3]["date"]


def test_isolated_trades_fold_residual_and_scope_or_invalid_prices():
    rows = fixtures()
    baseline = cell(rows, [trade(rows, 2, 5)])
    candidate = cell(rows, [trade(rows, 9, 12)])
    candidate["metrics"]["price_return"] += 0.01  # open or unexplained equity: disclosed, not hidden
    result = diagnose_pair(rows, baseline, candidate)
    assert [item["category"] for item in result["overlap_components"]] == ["baseline_only", "candidate_only"]
    assert result["reconciliation"]["fold_residual_delta"] == pytest.approx(1000)
    assert result["exposure"]["session_counts"]["baseline_only"] > 0
    assert result["exposure"]["session_counts"]["candidate_only"] > 0
    with pytest.raises(ValueError, match="identical"):
        diagnose_pair(rows, baseline, {**candidate, "scenario": "cost_stress"})
    broken = copy.deepcopy(candidate)
    broken["trades"][0]["entry_reference_price"] = 999
    with pytest.raises(ValueError, match="reference prices"):
        diagnose_pair(rows, baseline, broken)
    broken = copy.deepcopy(candidate)
    broken["trades"][0]["net_profit"] = math.nan
    with pytest.raises(ValueError, match="finite"):
        diagnose_pair(rows, baseline, broken)
