"""Synthetic integration for bounded persistent research, not market findings."""
import csv
from datetime import date, timedelta
import hashlib
from types import SimpleNamespace

from marketlab import market_learning_engine as engine
from marketlab import price_formation_learning as price
from marketlab.autonomous_supervisor import run
from marketlab.research_memory import ResearchMemory
from marketlab.research_orchestrator import Store


def test_supervisor_executes_other_questions_and_evidence_selected_successor(tmp_path, monkeypatch):
    state = tmp_path / "state"
    state.mkdir()
    storage = SimpleNamespace(root=state, queue_path=state / "queue.sqlite3", memory_path=state / "memory.sqlite3", verify=lambda: None)
    Store(storage.queue_path)
    monkeypatch.setattr(engine, "_schedule_evidence_research", lambda *_: None)
    monkeypatch.setattr(engine, "_schedule_knowledge_transfer", lambda *_: None)
    monkeypatch.setattr(engine, "_schedule_followups", lambda *_: (
        {"id": "unused", "name": "unused", "execution_state": "READY"}, None))
    monkeypatch.setattr("marketlab.family_research.run_family_research", lambda **_: {
        "operation": "idle", "executed_now": 0, "new_market_backtests": 0, "next_executable_task": None})
    data = tmp_path / "data"
    hashes = {}
    for code in price.SYMBOLS:
        path = data / "daily/raw" / (code + ".csv")
        path.parent.mkdir(parents=True, exist_ok=True)
        # No volume: only C is inconclusive, never a global liquidity blocker.
        with path.open("w", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=["date", "symbol", "group", "market", "tradestatus", "open", "high", "low", "close"])
            writer.writeheader()
            for i in range(30):
                writer.writerow({"date": (date(2019, 1, 1) + timedelta(days=i)).isoformat(), "symbol": code,
                                 "group": "etf", "market": "SH", "tradestatus": "1", "open": 10 + i / 100,
                                 "high": 11 + i / 100, "low": 9 + i / 100, "close": 10 + i / 100})
        hashes[code] = hashlib.sha256(path.read_bytes()).hexdigest()
    monkeypatch.setattr(price, "EXPECTED_SHA256", hashes)
    assert engine.run(storage, data_root=data)["executed_now"] == 1
    receipt = run(storage, data_root=data, max_tasks=8, max_minutes=1)
    assert receipt["executed_now"] == 4 and receipt["new_market_backtests"] == 0
    tasks = {t["name"]: t for t in Store(storage.queue_path).list_tasks() if t["name"] in price.TASKS}
    assert len(tasks) == 4
    assert all(t["execution_state"] == "COMPLETED_VERIFIED" for t in tasks.values())
    assert tasks[price.TASKS[2]]["result"]["status"] == "INCONCLUSIVE"
    assert tasks[price.TASKS[3]]["depends_on"] == [tasks[price.TASKS[0]]["id"]]
    assert tasks[price.TASKS[3]]["result"]["observed_facts"]["paired_observations"] > 0
    memory = ResearchMemory(storage.memory_path)
    decisions = [r["claim"] for r in memory.recall("experience") if r["signature"].startswith("price-formation-director:")]
    assert any(d["selected"] and d["selected"]["name"] == price.TASKS[3] for d in decisions)
    assert decisions[-1]["selected"] is None
    before = len(Store(storage.queue_path).list_tasks()), len(memory.recall())
    assert run(storage, data_root=data, max_tasks=8, max_minutes=1)["executed_now"] == 0
    assert before == (len(Store(storage.queue_path).list_tasks()), len(memory.recall()))
