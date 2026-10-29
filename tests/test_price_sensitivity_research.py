"""Synthetic integration only; no market performance or network requests."""
import csv
from datetime import date, timedelta
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from marketlab import price_formation_learning as learning
from marketlab import price_formation_sensitivity as sensitivity
from marketlab import price_sensitivity_research as research
from marketlab.research_memory import ResearchMemory
from marketlab.research_orchestrator import Store


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


@pytest.fixture
def fixture(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    for name in ("price_sensitivity_research.py", "price_formation_sensitivity.py", "price_formation_learning.py",
                 "action_evidence.py", "data_authorization.py", "local_etf_research.py"):
        target = repo / "marketlab" / name
        target.parent.mkdir(exist_ok=True)
        target.write_text("# synthetic code fingerprint fixture\n")
    consent = repo / learning.CONSENT
    consent.parent.mkdir()
    consent.write_text(json.dumps({
        "schema_version": 1, "status": "granted", "provider": "baostock",
        "symbols": ["sh.510300", "sh.510500"], "data_start": "2019-01-01", "data_end": "2021-12-31",
        "local_raw_storage": True, "derived_historical_use": True, "redistribution": False,
        "external_model_processing": False,
        "permitted_purposes": ["local_historical_research", "derived_historical_use"],
        "retention_until": "2099-01-01", "license_or_permission_reference": "SYNTHETIC TEST ONLY"}))
    data = tmp_path / "synthetic_data"
    hashes = {}
    for code in learning.SYMBOLS:
        target = data / "daily/raw" / (code + ".csv")
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("w", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=["date", "symbol", "group", "market", "tradestatus",
                                                        "open", "high", "low", "close", "volume"])
            writer.writeheader()
            for i in range(60):
                writer.writerow({"date": (date(2019, 1, 1) + timedelta(days=i)).isoformat(), "symbol": code,
                                 "group": "etf", "market": "SH", "tradestatus": "1", "open": 100 + i,
                                 "high": 101 + i, "low": 99 + i, "close": 100 + i,
                                 "volume": 1000 + 10 * ((i * 7) % 11)})
        hashes[code] = sha(target.read_bytes())
    monkeypatch.setattr(learning, "EXPECTED_SHA256", hashes)
    events = repo / sensitivity.DEFAULT_EVENTS
    events.parent.mkdir(parents=True)
    events.write_text(json.dumps({"events": []}))
    report_path = repo / research.REPORT
    report_path.parent.mkdir()
    report_path.write_text(json.dumps(sensitivity.build_sensitivity(repo, data)))
    state = tmp_path / "state"
    state.mkdir()
    storage = SimpleNamespace(root=state, queue_path=state / "queue.sqlite3", memory_path=state / "memory.sqlite3",
                              verify=lambda: None)
    store = Store(storage.queue_path)
    parents = []
    for name in learning.TASKS:
        task = store.create(name, {}, key=name, retry_safe=True)
        record = learning.build_record(repo, data, name)
        store.run_pending({name: lambda *_, record=record: record}, task_ids=[task["id"]], max_tasks=1)
        assert store.get(task["id"])["execution_state"] == "COMPLETED_VERIFIED"
        parents.append(store.get(task["id"]))
    return repo, data, storage, store, parents


def test_dispatch_persists_recomputed_sensitivity_and_is_idempotent(fixture, monkeypatch):
    from marketlab import market_learning_engine as engine
    repo, data, storage, store, parents = fixture
    monkeypatch.setattr(engine, "ROOT", repo)
    task = research.schedule(store, storage, data, repo)
    assert task["depends_on"] == sorted(p["id"] for p in parents)
    assert engine._next_executable_task(store)["name"] == research.TASK
    receipt = engine._dispatch(store, task, storage)
    assert receipt["executed_now"] == 1 and receipt["new_market_backtests"] == 0
    completed = store.get(task["id"])
    assert completed["execution_state"] == "COMPLETED_VERIFIED", completed["error"]
    result = completed["result"]
    assert result["memory_persisted"] and result["baseline_reconciled"] and result["archived_report_reconciled"]
    assert result["a6_review"] == "REVIEW_PENDING"
    assert any(gap["reason"] == "UNESTIMABLE_NOT_MECHANISM_EVIDENCE" for gap in result["gaps"])
    assert "retrospective diagnostics" in " ".join(result["conditions"])
    assert "already revealed" in " ".join(result["limitations"])
    assert len(ResearchMemory(storage.memory_path).recall()) == 1
    assert research.schedule(store, storage, data, repo)["id"] == task["id"]
    assert engine._next_executable_task(store) is None
    assert [store.get(p["id"])["result"] for p in parents] == [p["result"] for p in parents]


def test_changed_source_creates_new_version_and_stale_task_cannot_persist(fixture):
    repo, data, storage, store, _ = fixture
    old = research.schedule(store, storage, data, repo)
    path = repo / "marketlab/price_sensitivity_research.py"
    path.write_text("# changed synthetic implementation\n")
    with pytest.raises(ValueError, match="changed after scheduling"):
        research.run_task(old, storage, repo)
    new = research.schedule(store, storage, data, repo)
    assert new["id"] != old["id"]
    assert new["payload"]["knowledge_id"] != old["payload"]["knowledge_id"]
    assert not ResearchMemory(storage.memory_path).recall()


def test_archived_report_mismatch_and_price_permission_fail_closed(fixture, monkeypatch):
    repo, data, storage, store, _ = fixture
    path = repo / research.REPORT
    report = json.loads(path.read_text())
    report["studies"][learning.TASKS[0]]["sh.510300"]["baseline"]["n"] += 1
    path.write_text(json.dumps(report))
    task = research.schedule(store, storage, data, repo)
    with pytest.raises(ValueError, match="archived report mismatch"):
        research.run_task(task, storage, repo)
    consent = repo / learning.CONSENT
    document = json.loads(consent.read_text())
    document["permitted_purposes"] = ["local_historical_research"]
    consent.write_text(json.dumps(document))
    task = research.schedule(store, storage, data, repo)
    monkeypatch.setattr(sensitivity, "_load", lambda *_: pytest.fail("price read without derived-use consent"))
    with pytest.raises(ValueError, match="derived historical use"):
        research.run_task(task, storage, repo)
    assert not ResearchMemory(storage.memory_path).recall()


def negative_index(repo):
    documents = []
    for year in ("2019", "2020", "2021"):
        base = repo / "negative" / year
        base.mkdir(parents=True)
        original = base / ("announcement.docx" if year == "2019" else "announcement.pdf")
        original.write_bytes(b"PK synthetic DOCX" if year == "2019" else b"%PDF synthetic PDF")
        text = base / "announcement.txt"
        text.write_text("510500 本基金过去三年未进行利润分配。")
        manifest = base / "manifest.json"
        url = "https://example.invalid/" + year
        manifest.write_text(json.dumps({"source_url": url, "symbol": "sh510500", "fiscal_year": year,
                                        "docx_sha256" if year == "2019" else "pdf_sha256": sha(original.read_bytes()),
                                        "text_sha256": sha(text.read_bytes())}))
        documents.append({"fiscal_year": year, "source_url": url, "role": "manager-hosted original",
                          "archive_manifest": str(manifest.relative_to(repo)), "manifest_sha256": sha(manifest.read_bytes()),
                          "original_file": str(original.relative_to(repo)), "original_sha256": sha(original.read_bytes()),
                          "text_sha256": sha(text.read_bytes()),
                          "citations": [{"section": "3.3", "verbatim": "本基金过去三年未进行利润分配。"}]})
    return {"events": [], "negative_evidence": [{
        "symbol": "sh510500", "finding": "no_cash_distribution", "is_event": False,
        "source_grade": "manager_annual_report_single_source", "window": {"start": "2019-01-02", "end": "2021-12-31"},
        "documents": documents, "limits": ["single manager assertion; no independent exchange list"]}]}


def test_negative_evidence_supports_docx_but_is_not_independent_absence(fixture):
    repo, *_ = fixture
    index = negative_index(repo)
    (repo / sensitivity.DEFAULT_EVENTS).write_text(json.dumps(index))
    sources, assertions = research.evidence_sources(repo)
    assert any(source["path"].endswith("announcement.docx") for source in sources)
    assert assertions[0]["status"] == "VERIFIED_ARCHIVED_MANAGER_ASSERTION_NOT_INDEPENDENT_ABSENCE"
    original = repo / index["negative_evidence"][0]["documents"][0]["original_file"]
    original.write_bytes(b"tampered")
    with pytest.raises(ValueError, match="archive hash mismatch"):
        research.evidence_sources(repo)


def test_negative_evidence_rejects_wrong_identity_or_missing_quote(fixture):
    repo, *_ = fixture
    index = negative_index(repo)
    document = index["negative_evidence"][0]["documents"][0]
    path = repo / document["archive_manifest"]
    manifest = json.loads(path.read_text())
    manifest["symbol"] = "sh510300"
    path.write_text(json.dumps(manifest))
    document["manifest_sha256"] = sha(path.read_bytes())
    (repo / sensitivity.DEFAULT_EVENTS).write_text(json.dumps(index))
    with pytest.raises(ValueError, match="original/manifest mismatch"):
        research.evidence_sources(repo)
    manifest["symbol"] = "sh510500"
    path.write_text(json.dumps(manifest))
    document["manifest_sha256"] = sha(path.read_bytes())
    document["citations"][0]["verbatim"] = "a nonexistent quote"
    (repo / sensitivity.DEFAULT_EVENTS).write_text(json.dumps(index))
    with pytest.raises(ValueError, match="assertion missing"):
        research.evidence_sources(repo)


def test_supervisor_discovers_task_executes_and_then_stays_idle(fixture, monkeypatch):
    from marketlab import autonomous_supervisor as supervisor
    from marketlab import market_learning_engine as engine
    repo, data, storage, store, _ = fixture
    monkeypatch.setattr(engine, "ROOT", repo)
    for name in ("_schedule_followups", "_schedule_evidence_research", "_schedule_knowledge_transfer", "_schedule_price_research"):
        monkeypatch.setattr(engine, name, lambda *_: None)
    monkeypatch.setattr("marketlab.family_research.run_family_research", lambda **_: {
        "operation": "idle", "executed_now": 0, "new_market_backtests": 0, "next_executable_task": None})
    record = engine.initial_record()
    initial = store.create(engine.TASK, {"knowledge_id": record["knowledge_id"]},
                           key="market-learning:" + record["knowledge_id"], max_attempts=1, retry_safe=True)
    store.run_pending({engine.TASK: lambda *_: record}, task_ids=[initial["id"]], max_tasks=1)
    receipt = supervisor.run(storage, data_root=data, max_tasks=8, max_minutes=1)
    assert receipt["executed_now"] == 1 and receipt["new_market_backtests"] == 0
    task = next(t for t in store.list_tasks() if t["name"] == research.TASK)
    assert task["execution_state"] == "COMPLETED_VERIFIED", task["error"]
    counts = len(store.list_tasks()), len(ResearchMemory(storage.memory_path).recall())
    assert supervisor.run(storage, data_root=data, max_tasks=8, max_minutes=1)["executed_now"] == 0
    assert counts == (len(store.list_tasks()), len(ResearchMemory(storage.memory_path).recall()))


def test_original_task_baseline_cannot_be_changed_by_matching_archive(fixture, monkeypatch):
    repo, data, storage, store, _ = fixture
    path = repo / research.REPORT
    report = json.loads(path.read_text())
    report["studies"][learning.TASKS[0]]["sh.510300"]["baseline"]["n"] += 1
    path.write_text(json.dumps(report))
    task = research.schedule(store, storage, data, repo)
    monkeypatch.setattr(sensitivity, "build_sensitivity", lambda *_: report)
    with pytest.raises(ValueError, match="original task baseline mismatch"):
        research.run_task(task, storage, repo)
    assert not ResearchMemory(storage.memory_path).recall()
