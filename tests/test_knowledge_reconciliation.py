"""Temporary queues only; real issuer arithmetic and synthetic transfer, no network."""
from copy import deepcopy
import csv
import hashlib
import json
from pathlib import Path
import shutil
from types import SimpleNamespace

import pytest

from marketlab import etf_wealth_learning as wealth
from marketlab import knowledge_reconciliation as reconciliation
from marketlab import wealth_knowledge_transfer as transfer
from marketlab.research_memory import ResearchMemory
from marketlab.research_orchestrator import Store

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def world(tmp_path, monkeypatch):
    repo, data = tmp_path / "repo", tmp_path / "prices"
    for code, rows in {
        "510300": [("2023-01-13", "4", "4", "4"), ("2023-01-16", "3.95", "3.936", "3.94")],
        "510500": [("2024-05-16", "5.513", "5.539", "5.555"), ("2024-05-17", "5.504", "5.426", "5.439")],
    }.items():
        path = data / "daily/raw" / (code + ".csv")
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(["date", "symbol", "tradestatus", "close", "preclose", "open"])
            writer.writerows((day, code, "1", close, preclose, opening)
                             for day, close, preclose, opening in rows)
        monkeypatch.setitem(wealth.EXPECTED_SHA256, code, hashlib.sha256(path.read_bytes()).hexdigest())
    mechanism = wealth.build_mechanism_record(ROOT, data)
    cash = wealth.build_cash_availability_record(ROOT, mechanism)
    moved = transfer.build_record(ROOT, [mechanism, cash])
    paths = {Path(a["path"]) for record in (mechanism, cash, moved) for a in record["source"]["artifacts"]}
    paths.update(ROOT / "marketlab" / name for name in reconciliation.CODE)
    for original in paths:
        if original.is_relative_to(ROOT):
            destination = repo / original.relative_to(ROOT)
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(original, destination)
    root = tmp_path / "state"
    root.mkdir()
    storage = SimpleNamespace(root=root, queue_path=root / "queue.sqlite3", memory_path=root / "memory.sqlite3")
    store, memory = Store(storage.queue_path), ResearchMemory(storage.memory_path)
    for name, record in zip(reconciliation.LEGACY, (mechanism, cash, moved)):
        for artifact in record["source"]["artifacts"]:
            path = Path(artifact["path"])
            if path.is_relative_to(ROOT):
                artifact["path"] = str(repo / path.relative_to(ROOT))
        memory.remember("theory", record["knowledge_id"], record)
        store.create(name, {}, key=name)
        outcome = store.run_next("test", {name: lambda name, payload, checkpoint, record=record: {
            **record, "execution": {"operations": [name]}}})
        assert store.get(outcome["id"])["execution_state"] == "COMPLETED_VERIFIED"
    return store, storage, data, repo


def execute(store, storage, repo):
    def handler(name, payload, checkpoint):
        task = next(t for t in store.list_tasks() if t["name"] == name and t["payload"] == payload)
        return reconciliation.run_task(task, storage, repo)
    outcome = store.run_next("test", dict.fromkeys(reconciliation.TASKS, handler))
    return store.get(outcome["id"])


def test_schedule_requires_all_legacy_receipts(tmp_path):
    storage = SimpleNamespace(root=tmp_path, queue_path=tmp_path / "q.sqlite3", memory_path=tmp_path / "m.sqlite3")
    store = Store(storage.queue_path)
    # Missing roots are never inspected on a fresh queue.
    reconciliation.schedule(store, storage, tmp_path / "missing", tmp_path / "missing-repo")
    assert store.list_tasks() == []
    for name in reconciliation.LEGACY[:2]:
        store.create(name, {}, key=name)
        store.run_next("test", {name: lambda name, payload, checkpoint: {"execution": {"operations": [name]}}})
    reconciliation.schedule(store, storage, tmp_path / "missing", tmp_path / "missing-repo")
    assert len(store.list_tasks()) == 2


def test_actual_recomputation_transfer_and_idempotence(world):
    store, storage, data, repo = world
    old_rows = deepcopy(store.list_tasks())
    old_memory = ResearchMemory(storage.memory_path).recall("theory")
    reconciliation.schedule(store, storage, data, repo)
    reconciliation.schedule(store, storage, data, repo)
    assert len(store.list_tasks()) == 5
    first = execute(store, storage, repo)
    assert first["execution_state"] == "COMPLETED_VERIFIED"
    evidence = first["result"]
    mechanism, cash = evidence["records"]
    assert mechanism["cash_examples"][1]["nominal_wealth_change_cny"] == "78.0000"
    assert cash["parent_knowledge_id"] == mechanism["knowledge_id"]
    second = execute(store, storage, repo)
    assert second["execution_state"] == "COMPLETED_VERIFIED"
    result = second["result"]
    assert result["source"]["parent_knowledge"] == [r["knowledge_id"] for r in evidence["records"]]
    assert all(result["checks"].values()) and all(result["conversion_checks"].values())
    assert "unsupported" not in " ".join(result["strategy_impact"])
    assert result["network_calls"] == result["new_market_backtests"] == 0
    assert result["a6_review"] == "REVIEW_PENDING" and result["memory_persisted"]
    assert second["depends_on"] == [first["id"]]
    task = next(t for t in store.list_tasks() if t["id"] == first["id"])
    assert not reconciliation.run_task(task, storage, repo)["memory_inserted"]
    assert not reconciliation.run_task(second, storage, repo)["memory_inserted"]
    reconciliation.schedule(store, storage, data, repo)
    assert len(store.list_tasks()) == 5
    assert store.list_tasks()[:3] == old_rows
    assert ResearchMemory(storage.memory_path).recall("theory")[:3] == old_memory


@pytest.mark.parametrize("changed", ["corporate_actions.py", "knowledge_reconciliation.py", "receipt_artifact", "consent", "index"])
def test_new_fingerprint_creates_new_tasks_without_overwrite(world, changed):
    store, storage, data, repo = world
    if changed in {"receipt_artifact", "consent", "index"}:
        path = repo / {"receipt_artifact": wealth.QUALITY, "consent": wealth.CONSENT, "index": wealth.INDEX}[changed]
    else:
        path = repo / "marketlab" / changed
    reconciliation.schedule(store, storage, data, repo)
    before = deepcopy(store.list_tasks())
    path.write_bytes(path.read_bytes() + b"\n")
    reconciliation.schedule(store, storage, data, repo)
    tasks = store.list_tasks()
    assert len(tasks) == 7 and tasks[:5] == before
    versions = {t["payload"]["version"] for t in tasks if t["name"] in reconciliation.TASKS}
    assert len(versions) == 2 and all(len(v) == 64 for v in versions)


@pytest.mark.parametrize("during", [False, True])
def test_execution_rejects_input_drift_before_persistence(world, monkeypatch, during):
    store, storage, data, repo = world
    reconciliation.schedule(store, storage, data, repo)
    path = repo / "marketlab/corporate_actions.py"
    task = next(t for t in store.list_tasks() if t["name"] == reconciliation.TASKS[0])
    old_memory = ResearchMemory(storage.memory_path).recall("theory")
    if during:
        original = wealth.build_cash_availability_record
        def drift(*args):
            record = original(*args)
            path.write_bytes(path.read_bytes() + b"\n")
            return record
        monkeypatch.setattr(wealth, "build_cash_availability_record", drift)
    else:
        path.write_bytes(path.read_bytes() + b"\n")
    with pytest.raises(ValueError, match="source drift"):
        reconciliation.run_task(task, storage, repo)
    assert ResearchMemory(storage.memory_path).recall("theory") == old_memory


def test_execution_rechecks_consent_without_persisting(world):
    store, storage, data, repo = world
    reconciliation.schedule(store, storage, data, repo)
    task = next(t for t in store.list_tasks() if t["name"] == reconciliation.TASKS[0])
    old_memory = ResearchMemory(storage.memory_path).recall("theory")
    path = repo / wealth.CONSENT
    consent = json.loads(path.read_text())
    consent["status"] = "deny"
    path.write_text(json.dumps(consent))
    with pytest.raises(ValueError, match="not granted"):
        reconciliation.run_task(task, storage, repo)
    assert ResearchMemory(storage.memory_path).recall("theory") == old_memory


def test_transfer_rejects_drift_since_parent_execution(world):
    store, storage, data, repo = world
    reconciliation.schedule(store, storage, data, repo)
    assert execute(store, storage, repo)["execution_state"] == "COMPLETED_VERIFIED"
    old_memory = ResearchMemory(storage.memory_path).recall("theory")
    path = repo / "marketlab/corporate_actions.py"
    path.write_bytes(path.read_bytes() + b"\n")
    task = next(t for t in store.list_tasks() if t["name"] == reconciliation.TASKS[1])
    with pytest.raises(ValueError, match="source drift"):
        reconciliation.run_task(task, storage, repo)
    assert ResearchMemory(storage.memory_path).recall("theory") == old_memory


def test_conversion_acceptance_really_executes_shared_code(monkeypatch):
    original = transfer.split_adjust_bars
    seen = []
    def checked(bars, events, symbol):
        if events[0]["kind"] == "share_conversion":
            seen.append(events[0]["conversion_ratio"])
        return original(bars, events, symbol)
    monkeypatch.setattr(transfer, "split_adjust_bars", checked)
    result = transfer.build_record(ROOT, [
        {"knowledge_id": key, "evidence_state": {"numeric_checks": "DETERMINISTIC_VERIFIED"}}
        for key in transfer.PARENTS])
    assert seen and set(seen) == {"0.28032483"}
    assert len(result["conversion_checks"]) == 4 and all(result["conversion_checks"].values())
