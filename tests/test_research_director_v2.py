from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from shutil import copy2

import pytest

from marketlab.research_director_v2 import ResearchDirectorV2
from marketlab.research_memory import ResearchMemory
from marketlab.strategy_registry import StrategyRegistry


class Permission:
    def check(self, task):
        return {"allowed": task["name"] == "volatility_regime_diagnostic",
                "reason": "test permit" if task["name"] == "volatility_regime_diagnostic" else "no scope"}


def test_resume_registry_exhausted_budget_persists_proposal_without_search(tmp_path):
    state = Path(__file__).resolve().parents[1] / "runs/autonomous_strategy_optimization_v4_20261025"
    plan = state / "plan.json"
    result = state / "experiments" / sha256(plan.read_bytes()).hexdigest()[:16] / "raw_result.json"
    registry = StrategyRegistry(tmp_path / "queue.sqlite3")
    copy2(state / "memory.sqlite3", tmp_path / "memory.sqlite3")
    recovery = registry.recover(plan, result, tmp_path / "memory.sqlite3")
    assert recovery["memory_verified"] == 72
    memory = ResearchMemory(tmp_path / "memory.sqlite3")
    proposal = ResearchDirectorV2().resume_registry(registry, memory)
    assert proposal["status"] == "EXHAUSTED_RESEARCH_BUDGET"
    assert proposal["strategy_count"] == 72
    assert proposal["baseline_id"] == "c75dc29bd2a4730c"
    assert len(proposal["blockers"]) == 3
    assert proposal["budget"] == {"candidates_used": 72, "candidate_cap": 72,
                                   "backtests_used": 432, "backtest_cap": 432}
    assert proposal["eligible"] is False
    assert proposal["new_search_authorized"] is False
    assert proposal["independent_new_window"] is False
    assert all(proposal["freeze_preconditions"][key] for key in
               ("signal", "cost", "risk", "search", "untouched_data"))
    assert "not a causal" in proposal["evidence"]["causal_attribution"]
    assert "retest" in proposal["hypothesis"]["statement"]
    assert len(registry.list()) == 72
    assert memory.recall("experience")[-1]["claim"] == proposal
    assert ResearchDirectorV2().resume_registry(registry, memory) == proposal
    assert len([row for row in memory.recall("experience") if row["signature"] == proposal["id"]]) == 1
    baseline = registry.get(proposal['baseline_id'])
    registry.register({'strategy_id': 'new-mechanism-draft', 'parent_strategy_id': baseline['strategy_id'],
        'hypothesis': 'untested mechanism', 'parameters': {'structure': 'not-an-old-grid-neighbor'},
        'risk_contract': {'long_only': True}, 'evaluation_contract': {'independent_validation_required': True},
        'provenance': baseline['provenance']})
    assert len(registry.list()) == 73
    assert ResearchDirectorV2().resume_registry(registry, memory) == proposal


def test_resume_registry_rejects_unverified_memory(tmp_path):
    state = Path(__file__).resolve().parents[1] / "runs/autonomous_strategy_optimization_v4_20261025"
    plan = state / "plan.json"
    result = state / "experiments" / sha256(plan.read_bytes()).hexdigest()[:16] / "raw_result.json"
    registry = StrategyRegistry(tmp_path / "queue.sqlite3")
    registry.recover(plan, result)
    memory = ResearchMemory(tmp_path / "memory.sqlite3")
    with pytest.raises(ValueError, match="Registry and persisted Memory"):
        ResearchDirectorV2().resume_registry(registry, memory)
    assert memory.recall() == []


@pytest.mark.parametrize("tamper", [
    "search_candidates", "resource_candidates", "search_backtests", "resource_backtests",
    "result_backtests", "duplicate_plan_candidate", "duplicate_result_candidate",
])
def test_resume_registry_rejects_tampered_budget_or_candidate_length(tmp_path, monkeypatch, tamper):
    state = Path(__file__).resolve().parents[1] / "runs/autonomous_strategy_optimization_v4_20261025"
    plan_path = state / "plan.json"
    result_path = state / "experiments" / sha256(plan_path.read_bytes()).hexdigest()[:16] / "raw_result.json"
    registry = StrategyRegistry(tmp_path / "queue.sqlite3")
    copy2(state / "memory.sqlite3", tmp_path / "memory.sqlite3")
    registry.recover(plan_path, result_path, tmp_path / "memory.sqlite3")
    memory = ResearchMemory(tmp_path / "memory.sqlite3")
    entries = registry.list()
    plan, result = json.loads(plan_path.read_bytes()), json.loads(result_path.read_bytes())
    if tamper == "search_candidates":
        plan["search"]["candidate_count"] = 71
    elif tamper == "resource_candidates":
        plan["resource_budget"]["max_candidates"] = 71
    elif tamper == "search_backtests":
        plan["search"]["backtest_cap"] = 431
    elif tamper == "resource_backtests":
        plan["resource_budget"]["max_backtests"] = 431
    elif tamper == "result_backtests":
        result["backtest_count"] = 431
    elif tamper == "duplicate_plan_candidate":
        plan["candidates"].append(deepcopy(plan["candidates"][0]))
    else:
        result["candidates"].append(deepcopy(result["candidates"][0]))
    plan_raw = json.dumps(plan).encode()
    result["plan_sha256"] = sha256(plan_raw).hexdigest()
    result_raw = json.dumps(result).encode()
    entries[0]["provenance"]["plan_sha256"] = sha256(plan_raw).hexdigest()
    entries[0]["provenance"]["raw_result_sha256"] = sha256(result_raw).hexdigest()
    monkeypatch.setattr(registry, "list", lambda: entries)
    original_read = Path.read_bytes
    monkeypatch.setattr(Path, "read_bytes", lambda path: (
        plan_raw if path == plan_path else result_raw if path == result_path else original_read(path)))
    before = memory.recall("experience")
    with pytest.raises(ValueError, match="V4 search budget cannot be verified"):
        ResearchDirectorV2().resume_registry(registry, memory)
    assert memory.recall("experience") == before


def test_evidence_derived_false_hypothesis_and_authorized_candidate_only():
    history = [
        {"task_id": "official-1", "kind": "official_event_review",
         "result": {"adjusted_series_reconciles": False}},
        {"task_id": "diag-1", "kind": "validation_regime_diagnosis", "result": {
            "sh.510300": {"breakout_next_10_close_mean": -0.02},
            "sh.510500": {"breakout_next_10_close_mean": -0.01}}},
    ]
    theory = [{"category": "theory", "title": "Data-snooping bootstrap",
               "source_url": "https://api.crossref.org/works/10.1111/x",
               "sha256": "a" * 64, "method": "Crossref metadata"}]
    director = ResearchDirectorV2()
    candidates = director.propose(history, theory)
    diag = next(x for x in candidates if x["kind"] == "volatility_regime_diagnostic")
    assert diag["hypothesis"]["evidence_sources"] == ["diag-1", "https://api.crossref.org/works/10.1111/x"]
    assert diag["hypothesis"]["falsification"]
    assert next(x for x in candidates if x["kind"] == "510500_test_quality_release")["data_feasible"] is False
    assert director.choose(history, theory, Permission())["kind"] == "volatility_regime_diagnostic"
    completed = [{"research_direction": diag["id"]}]
    assert all(x["id"] != diag["id"] for x in director.propose(history + completed, theory))


def test_any_learned_method_yields_falsifiable_non_executable_appraisal():
    history = [{"task_id": "prior-finding", "kind": "validation", "hypothesis": "historic claim",
                "result": {"summary": "observed"}}]
    literature = [{"category": "theory", "title": "A causal identification method",
                   "source_url": "https://api.crossref.org/works/10.1234/example",
                   "claim": "Abstract text is unverified", "marketlab_evidence_status": "literature_only_unverified_in_marketlab"}]
    director = ResearchDirectorV2()
    candidates = director.propose(history, literature)
    candidate = next(row for row in candidates if row["kind"] == "literature_method_appraisal")
    assert candidate["hypothesis"]["evidence_sources"] == ["prior-finding", literature[0]["source_url"]]
    assert candidate["hypothesis"]["falsification"]
    assert candidate["scope"]["data_access"] == "none"
    ranked = director.rank(history, literature, Permission())
    candidate = next(row for row in ranked if row["kind"] == "literature_method_appraisal")
    assert candidate["eligible"] is False


def test_no_claim_without_sufficient_prior_evidence():
    history = [{"task_id": "thin", "kind": "validation_regime_diagnosis",
                "result": {"sh.510300": {"breakout_next_10_close_mean": 0.01},
                           "sh.510500": {"breakout_next_10_close_mean": -0.01}}}]
    assert not any(x["kind"] == "volatility_regime_diagnostic"
                   for x in ResearchDirectorV2().propose(history, []))
