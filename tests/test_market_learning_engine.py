from types import SimpleNamespace

import pytest

from marketlab.market_learning_engine import (
    AREA_RESEARCH, EQUITY_TASK, NEXT_TASK, TASK, fred_data_readiness, initial_record, run,
    _local_equity_readiness, _schedule_followups,
)
from marketlab.research_memory import ResearchMemory
from marketlab.research_orchestrator import Store


def storage_at(root):
    root.mkdir(exist_ok=True)
    queue_path = root / "queue.sqlite3"
    Store(queue_path)
    return SimpleNamespace(queue_path=queue_path, memory_path=root / "memory.sqlite3",
                           root=root, verify=lambda: None)


def test_initial_record_is_inconclusive_and_validated():
    record = initial_record()
    assert record["status"] == "INCONCLUSIVE"
    assert len(record["research_areas"]) == 6
    assert record["empirical_result"] is None
    assert len(record["mechanism"]) == 3
    assert record["evidence_state"]["a6_review"].startswith("unavailable")
    with pytest.raises(ValueError, match="empirical support"):
        from marketlab.market_learning_engine import validate_record
        validate_record({**record, "status": "EMPIRICALLY_SUPPORTED"})


def _run_until_idle(storage, monkeypatch, fault):
    from marketlab import autonomous_supervisor as supervisor
    from marketlab.market_learning_engine import _local_equity_readiness

    # This regression isolates the original six-area scheduler; issuer research has separate integration coverage.
    monkeypatch.setattr("marketlab.market_learning_engine._schedule_evidence_research", lambda *_: None)
    monkeypatch.setattr("marketlab.market_learning_engine._schedule_price_research", lambda *_: None)
    monkeypatch.setattr("marketlab.market_learning_engine._schedule_knowledge_transfer", lambda *_: None)
    monkeypatch.delenv("MARKETLAB_FRED_API_KEY", raising=False)
    monkeypatch.delenv("FRED_API_KEY", raising=False)
    if fault != "missing_fred":
        monkeypatch.setenv("FRED_API_KEY", "fixture-only-no-request")
    a6_status = "unconnected" if fault == "missing_a6" else "configured_unverified"
    monkeypatch.setattr("marketlab.market_learning_engine._a6_connection_status", lambda: a6_status)
    if fault != "missing_equity":
        def fixture_equity_readiness():
            result = _local_equity_readiness()
            result.update({"status": "fixture_scope_only", "scope_status": "READY_TEST_FIXTURE",
                           "performance_use_permitted": True, "test_fixture_not_market_data": True})
            return result
        monkeypatch.setattr("marketlab.market_learning_engine._local_equity_readiness", fixture_equity_readiness)
    monkeypatch.setattr("marketlab.family_research.run_family_research", lambda **_kwargs: {
        "operation": "idle", "executed_now": 0, "new_market_backtests": 0,
        "next_executable_task": {"name": "independent_family_task_waiting_on_its_own_resource"}})
    return supervisor.run(storage, max_tasks=12, max_minutes=1)


@pytest.mark.parametrize("fault", ["missing_fred", "missing_equity", "missing_a6"])
def test_missing_optional_resource_does_not_stop_independent_learning(fault, tmp_path, monkeypatch):
    storage = storage_at(tmp_path / fault)
    receipt = _run_until_idle(storage, monkeypatch, fault)

    assert receipt["executed_now"] == 9  # initial record + six areas + two local readiness checks
    assert receipt["new_market_backtests"] == 0
    assert all(cycle.get("independent_of_family_next_task") for cycle in receipt["cycles"]
               if cycle.get("operation", "").startswith("market_learning"))
    areas = ResearchMemory(storage.memory_path).recall("theory")
    assert len(areas) == 1 + len(AREA_RESEARCH)
    assert {entry["research_area"] for entry in areas if entry.get("research_area")} == {
        area for _slug, area, _path, _question in AREA_RESEARCH}
    assert all(entry["status"] == "INCONCLUSIVE" for entry in areas)
    assert all(entry["a6_review"] == "REVIEW_PENDING" for entry in areas if entry.get("research_area"))
    assert all(entry["deterministic_review"]["status"] == "PASS_WITH_DISCLOSED_GAP"
               for entry in areas if entry.get("research_area"))

    tasks = Store(storage.queue_path).list_tasks()
    assert all(task["execution_state"] == "COMPLETED_VERIFIED" for task in tasks)
    fred = next(task["result"] for task in tasks if task["name"] == NEXT_TASK)
    assert fred["status"] == ("BLOCKED_CREDENTIAL" if fault == "missing_fred" else "BLOCKED_NETWORK_BUDGET")
    assert fred["network_calls"] == 0
    equity = next(task["result"] for task in tasks if task["name"] == EQUITY_TASK)
    assert equity["scope_status"] == ("BLOCKED_PERFORMANCE_PERMISSION" if fault == "missing_equity" else "READY_TEST_FIXTURE")
    assert equity["performance_use_permitted"] is (fault != "missing_equity")
    assert equity["market_data_read"] is False
    assert equity["a6_review"] == "REVIEW_PENDING"
    assert run(storage)["executed_now"] == 0


def test_stale_legacy_readiness_results_are_preserved_and_rechecked(tmp_path):
    storage = storage_at(tmp_path)
    store = Store(storage.queue_path)
    fred_current = fred_data_readiness(credential_present=False)
    fred_legacy = {**fred_current, "status": "credential_missing"}
    equity_current = _local_equity_readiness()
    equity_legacy = {key: value for key, value in equity_current.items()
                     if key not in {"scope_status", "performance_use_permitted", "a6_review"}}
    fred_old = store.create(NEXT_TASK, {}, key="legacy-fred", retry_safe=True)
    equity_old = store.create(EQUITY_TASK, {}, key="legacy-equity", retry_safe=True)
    store.run_pending({NEXT_TASK: lambda *_: fred_legacy,
                       EQUITY_TASK: lambda *_: equity_legacy}, max_tasks=2,
                      task_ids=[fred_old["id"], equity_old["id"]])

    fred, equity = _schedule_followups(store, storage)
    assert fred["id"] != fred_old["id"] and fred["execution_state"] == "READY"
    assert equity["id"] != equity_old["id"] and equity["execution_state"] == "READY"
    assert store.get(fred_old["id"])["result"]["status"] == "credential_missing"
    assert "scope_status" not in store.get(equity_old["id"])["result"]


def test_fred_blocker_is_deduplicated_until_readiness_changes(tmp_path, monkeypatch):
    storage = storage_at(tmp_path)
    _run_until_idle(storage, monkeypatch, "missing_fred")
    before = len(Store(storage.queue_path).list_tasks())
    assert run(storage)["executed_now"] == 0
    assert len(Store(storage.queue_path).list_tasks()) == before

    # A newly present credential changes the fingerprint, but the existing network-budget gate still blocks collection.
    monkeypatch.setenv("FRED_API_KEY", "fixture-only-no-request")
    retried = run(storage)
    assert retried["operation"] == NEXT_TASK
    assert retried["result"]["status"] == "BLOCKED_NETWORK_BUDGET"
    assert retried["result"]["network_calls"] == 0
    after = len(Store(storage.queue_path).list_tasks())
    assert after == before + 1
    assert run(storage)["executed_now"] == 0
    assert len(Store(storage.queue_path).list_tasks()) == after


def test_fred_readiness_checks_local_rights_without_network():
    status = fred_data_readiness(credential_present=False)
    assert status["status"] == "BLOCKED_CREDENTIAL"
    assert status["series_checks"] == 3
    assert status["network_calls"] == 0


def test_fred_readiness_rejects_missing_consent(tmp_path):
    status = fred_data_readiness(tmp_path / "absent.json")
    assert status["status"] == "BLOCKED_PERMISSION"
    assert status["network_calls"] == 0


def test_equity_readiness_is_local_and_not_performance_permission():
    status = _local_equity_readiness()
    assert status["status"] == "equity_series_unavailable"
    assert status["scope_status"] == "BLOCKED_PERFORMANCE_PERMISSION"
    assert status["performance_use_permitted"] is False
    assert status["network_calls"] == 0
    assert status["market_data_read"] is False
