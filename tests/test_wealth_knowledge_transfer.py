"""Synthetic acceptance only; no market history or strategy search."""
from copy import deepcopy
from pathlib import Path

import pytest

from marketlab.backtest import run_backtest
from marketlab.optimization_evaluation import validate_accounting_basis
from marketlab.position_execution import execute_targets
from marketlab.wealth_knowledge_transfer import PARENTS, build_record

ROOT = Path(__file__).resolve().parents[1]


def parents():
    return [{"knowledge_id": key, "evidence_state": {"numeric_checks": "DETERMINISTIC_VERIFIED"}}
            for key in PARENTS]


def test_applied_code_acceptance_executes_real_guards_and_settlement():
    record = build_record(ROOT, parents())
    original_nine = {"price_and_wealth_returns_separate", "ex_price_drop_offset_by_receivable",
                     "receivable_not_spendable", "reference_is_not_execution_price",
                     "adjusted_price_cash_double_count_rejected", "unreconciled_split_strategy_rejected",
                     "a7_a8_split_scale_rejected", "a7_a8_wealth_mislabel_rejected",
                     "a7_a8_equity_error_rejected"}
    split_only_checks = {"split_only_strategy_accepted_with_matching_events",
                         "split_only_mismatched_ratio_rejected", "split_only_double_adjustment_rejected",
                         "split_only_dividend_adjusted_rejected", "a7_a8_split_only_accepted_when_consistent"}
    assert set(record["checks"]) == original_nine | split_only_checks and all(record["checks"].values())
    assert record["synthetic_only"] and not record["market_data_read"]
    assert record["new_market_backtests"] == 0
    assert record == build_record(ROOT, parents())
    with pytest.raises(ValueError, match="verified"):
        build_record(ROOT, parents()[:1])


@pytest.mark.parametrize("metadata", [{"adjustment": "qfq"}, {"adjustment": "hfq"}, {"adjustflag": "2"}])
def test_shared_bar_guard_reaches_direct_execution(metadata):
    bars = [{"date": "2020-01-01", "open": 10, "high": 11, "low": 9, "close": 10,
             "volume": 100000, **metadata}]
    with pytest.raises(ValueError, match="adjustment"):
        run_backtest(bars)
    with pytest.raises(ValueError, match="adjustment"):
        execute_targets(bars, None, [.30])


@pytest.mark.parametrize("bad", [{"price_basis": "qfq"}, {"split_adjustment_applied": False},
                                  {"return_basis": "cash_dividend_included_single_price_source"},
                                  {"receivables": 100}, {"ending_equity": 100001}])
def test_a7_a8_gate_rejects_mixed_scales_or_wealth(bad):
    metrics = {"initial_cash": 100000, "ending_equity": 100000, "net_profit": 0,
               "price_return": 0, "return_basis": "price_only"}
    original = deepcopy(metrics)
    validate_accounting_basis(metrics)
    with pytest.raises(ValueError):
        validate_accounting_basis({**metrics, **bad})
    assert metrics == original


SPLIT_ONLY = {"price_basis": "split_only", "split_adjustment_applied": True}


def test_a7_a8_gate_accepts_split_only_only_when_marked_consistently():
    metrics = {"initial_cash": 100000, "ending_equity": 100000, "net_profit": 0,
               "price_return": 0, "return_basis": "price_only"}
    validate_accounting_basis({**metrics, **SPLIT_ONLY, "splits": [{"event_id": "x"}]})
    validate_accounting_basis({**metrics, **SPLIT_ONLY})
    for bad in ({"price_basis": "split_only"}, {"split_adjustment_applied": True},
                {**SPLIT_ONLY, "split_adjustment_applied": False}, {"splits": [{"event_id": "x"}]},
                {**SPLIT_ONLY, "dividend_adjusted_prices": True}, {**SPLIT_ONLY, "price_basis": "qfq"},
                {**SPLIT_ONLY, "ending_equity": 100001}):
        with pytest.raises(ValueError):
            validate_accounting_basis({**metrics, **bad})
