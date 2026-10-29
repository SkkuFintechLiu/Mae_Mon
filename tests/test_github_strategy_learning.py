from marketlab import github_strategy_learning as learning
from pathlib import Path
from types import SimpleNamespace

import pytest

from marketlab.research_memory import ResearchMemory
from marketlab.research_orchestrator import Store

ROOT = Path(__file__).resolve().parents[1]


def test_record_leads_and_apply_synthetic_check_idempotently(tmp_path):
    memory = ResearchMemory(tmp_path / "memory.sqlite3")
    first = learning.learn(memory)
    assert first["sources_reviewed"] == 6
    assert first["knowledge_inserted"] == 6
    assert first["synthetic_check"]["passed"] is True
    assert first["pobo_synthetic_check"]["passed"] is True
    assert first["sma_synthetic_check"]["passed"] is True
    assert first["sma_synthetic_check"]["trade_count"] == 1
    assert first["temporal_synthetic_check"]["counts"]["purged"] == 2
    assert first["zscore_synthetic_check"]["trade_count"] == 1
    assert "rolling_zscore_long_entry" in next(item for item in memory.recall("strategy") if item["name"] == "minibt-zscore")["synthetic_check"]
    assert first["pobo_synthetic_check"]["stock_final_cash"] == "103"
    assert first["pobo_synthetic_check"]["other_final_cash"] == "100"
    assert first["real_market_backtests"] == 0
    assert first["external_code_executed"] is False
    entries = memory.recall("strategy")
    assert len(entries) == 6
    assert all(item["status"] == "HYPOTHESIS" and item["review"] == "REVIEW_PENDING" for item in entries)
    assert next(item for item in entries if item["name"] == "minibt-zscore")["synthetic_check"]
    assert "next_open_entry_exit" in next(item for item in entries if item["name"] == "qbot-sma")["synthetic_check"]
    assert "train_boundary_exclusive" in next(item for item in entries if item["name"] == "trade-learn")["synthetic_check"]
    pobo = next(item for item in entries if item["name"] == "poboquant")
    assert "checkpoint_restore" in pobo["synthetic_check"]
    assert pobo["synthetic_source"].startswith("https://github.com/qmhedging/poboquant/blob/")
    assert learning.learn(memory)["knowledge_inserted"] == 0
    assert len(memory.recall("strategy")) == 6


def test_queue_is_opt_in_and_records_verified_result(tmp_path):
    storage = SimpleNamespace(root=tmp_path, queue_path=tmp_path / "queue.sqlite3",
                              memory_path=tmp_path / "memory.sqlite3")
    memory, store = ResearchMemory(storage.memory_path), Store(storage.queue_path)
    assert learning.schedule(store, storage, ROOT) is None
    learning.learn(memory)
    task = learning.schedule(store, storage, ROOT)
    assert learning.schedule(store, storage, ROOT)["id"] == task["id"]
    store.run_pending({learning.TASK: lambda name, payload, checkpoint: learning.run_task(task, storage, ROOT)},
                      max_tasks=1, task_ids=[task["id"]])
    finished = store.get(task["id"])
    assert finished["execution_state"] == "COMPLETED_VERIFIED"
    assert finished["result"]["memory_persisted"] is True
    assert finished["result"]["network_calls"] == 0
    assert finished["result"]["knowledge_inserted"] == 0


def test_queue_fails_closed_on_source_drift(tmp_path):
    storage = SimpleNamespace(root=tmp_path, queue_path=tmp_path / "queue.sqlite3",
                              memory_path=tmp_path / "memory.sqlite3")
    memory, store = ResearchMemory(storage.memory_path), Store(storage.queue_path)
    learning.learn(memory)
    task = learning.schedule(store, storage, ROOT)
    task["payload"]["version"] = "different"
    with pytest.raises(ValueError, match="source drift"):
        learning.run_task(task, storage, ROOT)
