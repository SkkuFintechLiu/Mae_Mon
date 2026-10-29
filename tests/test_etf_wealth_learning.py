import csv
import hashlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from marketlab import etf_wealth_learning as wealth
from marketlab.autonomous_supervisor import run as supervisor_run
from marketlab.market_learning_engine import run
from marketlab.research_director_v2 import ResearchDirectorV2
from marketlab.research_memory import ResearchMemory
from marketlab.research_orchestrator import Store

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def prices(tmp_path, monkeypatch):
    # Synthetic rows exercise accounting against actual archived notice terms, not market performance.
    data_root = tmp_path / "prices"
    values = {
        "510300": [("2023-01-13", "4", "4", "4"), ("2023-01-16", "3.95", "3.936", "3.94")],
        "510500": [("2024-05-16", "5.513", "5.539", "5.555"), ("2024-05-17", "5.504", "5.426", "5.439")],
    }
    for code, rows in values.items():
        path = data_root / "daily/raw" / (code + ".csv")
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(["date", "symbol", "tradestatus", "close", "preclose", "open"])
            writer.writerows((day, code, "1", close, preclose, opening) for day, close, preclose, opening in rows)
        monkeypatch.setitem(wealth.EXPECTED_SHA256, code, hashlib.sha256(path.read_bytes()).hexdigest())
    return data_root


def test_primary_notice_arithmetic_and_simulation_boundaries(prices):
    record = wealth.build_mechanism_record(ROOT, prices)
    assert len(record["cash_event_terms"]) == 18
    assert record["cash_examples"][0]["nominal_wealth_change_cny"] == "14.0000"
    example = record["cash_examples"][1]
    assert example["price_change_cny"] == "-9.000"
    assert example["nominal_wealth_change_cny"] == "78.0000"
    assert example["ex_date_dividend_receivable_cny"] == "87.0000"
    assert example["ex_date_dividend_spendable_cash_cny"] == "0"
    assert example["price_return_pct"].startswith("-0.163")
    assert example["conditional_wealth_return_pct"].startswith("1.414")
    assert record["split_check"]["illustrative_holder"]["after_units"] == 1146
    assert record["split_check"]["exact_asset_conservation"].startswith("INCONCLUSIVE")
    from decimal import Decimal
    split = record["split_check"]
    assert Decimal(split["rounded_nav_product_residual_cny"]) > Decimal(split["nav_rounding_error_bound_cny"])
    assert abs(Decimal(split["residual_after_funding_proxy_cny"])) < Decimal(split["nav_rounding_error_bound_cny"])
    assert record["separate_2015_conversion"]["ratio"] == "0.28032483"
    assert record["existing_ledger_check"]["real_investor_evidence"] is False
    assert record["existing_ledger_check"]["cash_rebuilt_cny"] == "997.0705"
    assert record["empirical_result"] is None
    assert record["a6_review"] == "REVIEW_PENDING"
    assert record["network_calls"] == record["new_market_backtests"] == 0
    assert record["adjusted_price_quality"]["qfq"]["status"] == "INCONCLUSIVE"


def test_director_selects_one_executable_followup_then_stops(prices):
    parent = wealth.build_mechanism_record(ROOT, prices)
    director = ResearchDirectorV2()
    decision = director.select_market_learning_followup(parent)
    assert decision["selected"]["name"] == wealth.FOLLOWUP
    assert decision["selected"]["max_tasks"] == 1
    followup = wealth.build_cash_availability_record(ROOT, parent)
    assert [c["calendar_days_ex_to_payment"] for c in followup["calculations"]] == [3, 5]
    assert followup["calculations"][1]["payment_transition"]["wealth_delta_from_transfer_cny"] == "0"
    assert followup["calculations"][1]["actual_broker_credit_date"] == "INCONCLUSIVE"
    assert followup["existing_settlement_trace_check"]["recognition_cash_cny"] == "49"
    assert followup["existing_settlement_trace_check"]["recognition_receivable_cny"] == "6"
    assert not followup["existing_settlement_trace_check"]["actual_account_evidence"]
    final = director.select_market_learning_followup(parent, followup)
    assert final["selected"] is None
    assert len(final["deferred"]) == 4
    assert not final["new_search_authorized"]


def test_permission_and_changed_price_snapshot_fail_before_knowledge(prices, monkeypatch):
    original = wealth.read_consent
    monkeypatch.setattr(wealth, "read_consent", lambda _: (_ for _ in ()).throw(ValueError("permission denied")))
    with pytest.raises(ValueError, match="permission denied"):
        wealth.build_mechanism_record(ROOT, prices)
    monkeypatch.setattr(wealth, "read_consent", original)
    with (prices / "daily/raw/510500.csv").open("a") as stream:
        stream.write("corrupted\n")
    with pytest.raises(ValueError, match="snapshot changed"):
        wealth.build_mechanism_record(ROOT, prices)


def test_supervisor_persists_mechanism_and_followup_without_market_search(prices, tmp_path, monkeypatch):
    root = tmp_path / "state"
    root.mkdir()
    storage = SimpleNamespace(root=root, queue_path=root / "queue.sqlite3", memory_path=root / "memory.sqlite3", verify=lambda: None)
    Store(storage.queue_path)
    monkeypatch.setattr("marketlab.market_learning_engine._schedule_price_research", lambda *_: None)
    monkeypatch.setattr("marketlab.market_learning_engine._schedule_knowledge_transfer", lambda *_: None)
    monkeypatch.setattr("marketlab.family_research.run_family_research", lambda **_: {
        "operation": "idle", "executed_now": 0, "new_market_backtests": 0, "next_executable_task": None})
    # Reproduce the real persisted queue: every older task is already complete, so nothing else can refresh dependencies.
    with monkeypatch.context() as legacy:
        legacy.setattr("marketlab.market_learning_engine._schedule_evidence_research", lambda *_: None)
        assert supervisor_run(storage, data_root=prices, max_tasks=12, max_minutes=1)["executed_now"] == 9
    receipt = supervisor_run(storage, data_root=prices, max_tasks=8, max_minutes=1)
    assert receipt["executed_now"] == 2
    assert receipt["new_market_backtests"] == 0
    tasks = Store(storage.queue_path).list_tasks()
    for name in (wealth.TASK, wealth.FOLLOWUP):
        task = next(t for t in tasks if t["name"] == name)
        assert task["execution_state"] == "COMPLETED_VERIFIED"
        assert task["result"]["memory_persisted"]
    followup = next(t for t in tasks if t["name"] == wealth.FOLLOWUP)
    assert len(followup["depends_on"]) == 1
    signatures = {r["signature"] for r in ResearchMemory(storage.memory_path).recall("theory")}
    assert {"etf-corporate-actions-wealth-v1", "etf-dividend-cash-availability-v1"} <= signatures
    assert run(storage, data_root=prices)["executed_now"] == 0
    assert len(Store(storage.queue_path).list_tasks()) == len(tasks)


def test_result_pdf_must_match_index_pinned_hash():
    notice = "data/actions/sh510500/issuer/2022-08-29/manifest.json"
    with pytest.raises(ValueError, match="integrity failure"):
        wealth._notice(ROOT, notice, [], expected_pdf_sha256="0" * 64)
    text = wealth._notice(ROOT, notice, [], expected_pdf_sha256="28a13a3885ce2da1769f45cc7da8a361243e18b4022020780106b9200d8cad19")
    assert "1.14539" in text


def test_zero_change_adjusted_prices_are_not_classified_as_error(prices):
    path = prices / "daily/qfq/510500.csv"
    path.parent.mkdir()
    path.write_text("date,symbol,tradestatus,close,preclose,open\n2024-05-16,510500,1,5,5,5\n2024-05-17,510500,1,5,5,5\n")
    record = wealth.build_mechanism_record(ROOT, prices)
    check = record["adjusted_price_quality"]["qfq"]
    assert check["close_change_pct"] == "0.000000"
    assert check["status"] == "OBSERVED_ADJUSTED_CLOSE_CHANGE_NOT_VALIDATED"
    assert not check["cleared_for_total_return"]


def test_evidence_scheduler_normalizes_relative_paths(prices, tmp_path):
    import os
    from marketlab.market_learning_engine import _schedule_evidence_research
    root = tmp_path / "state"
    root.mkdir()
    storage = SimpleNamespace(root=root, queue_path=root / "queue.sqlite3", memory_path=root / "memory.sqlite3")
    store = Store(storage.queue_path)
    _schedule_evidence_research(store, storage, Path(os.path.relpath(prices)))
    first = store.list_tasks()
    _schedule_evidence_research(store, storage, prices.resolve())
    assert len(first) == len(store.list_tasks()) == 1
    assert first[0]["payload"]["data_root"] == str(prices.resolve())
