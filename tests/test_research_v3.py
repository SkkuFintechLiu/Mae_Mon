import hashlib
import json
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest

from marketlab.autonomous_research_v3 import _bootstrap_v2, serve, tick
from marketlab.research_critic_v2 import evaluate_experiment_v3
from marketlab.research_experiments_v3 import (
    EXPERIMENTS, WINDOWS, design_experiment, run_frozen_experiment,
)
from marketlab.research_memory import ResearchMemory
from marketlab.research_opportunities_v3 import ResearchOpportunityEngineV3


class Permit:
    def __init__(self):
        self.consent_path = Path("consent.json")
        self.decision = {"allowed": True, "reason": "existing scope", "authorization_id": "test",
                         "authorization_sha256": "a" * 64, "consent_sha256": hashlib.sha256(b"consent").hexdigest(),
                         "scope": {"symbols": ["sh.510300", "sh.510500"], "windows": WINDOWS,
                                   "purpose": "derived_historical_use", "source": "local_baostock_only"}}

    def check(self, task):
        assert task["payload"] == {"symbols": ["sh.510300", "sh.510500"], "windows": WINDOWS}
        return self.decision


def _finding():
    raw = {"result": {
        "sh.510300": {"high_count": 2, "low_count": 7},
        "sh.510500": {"high_count": 0, "low_count": 13},
    }, "evaluation": {"independent_oos_evidence": False}}
    return {"task_id": "v2-research", "kind": "volatility_regime_diagnostic",
            "result": raw, "research_direction": "v2-direction",
            "raw_result_sha256": "1" * 64, "critic_sha256": "2" * 64,
            "independent_evaluation": {"status": "reject", "checks": {
                "failure_conditions": {"verdict": "fail", "reasons": ["Frozen group-count criterion failed."]},
                "data_quality": {"verdict": "caution"}}}}


def test_opportunity_engine_reads_v2_critic_quality_and_theory_and_ranks_two_directions():
    history = [_finding(), {"task_id": "quality", "kind": "official_event_review",
                            "failure_reason": "no issuer ledger",
                            "result": {"adjusted_series_reconciles": False}}]
    knowledge = [{"category": "theory", "signature": "lit-1",
                  "source_url": "https://example.invalid/method", "title": "Block bootstrap"}]
    engine = ResearchOpportunityEngineV3()
    proposed = engine.propose(history, knowledge)
    assert {row["experiment_type"] for row in proposed} == {
        "robustness_falsification", "independent_window_replication", "corporate_action_reconciliation"}
    overlap = next(row for row in proposed if row["experiment_type"] == "robustness_falsification")
    assert overlap["availability_counts"] == {"sh.510300": 9, "sh.510500": 13}
    assert overlap["hypothesis"]["evidence_sources"][-1] == "https://example.invalid/method"
    ranked = engine.rank(history, knowledge, Permit())
    assert next(row for row in ranked if row["id"] == overlap["id"])["eligible"]
    blocked = [row for row in ranked if row["experiment_type"] != "robustness_falsification"]
    assert all(not row["eligible"] and row["preflight"]["reason"] for row in blocked)
    assert all("2024-01-01" not in json.dumps(row["scope"]) for row in proposed)
    assert engine.propose(history, knowledge)[0]["id"] == proposed[0]["id"]
    completed = {"task_id": "v3-done", "kind": "validation_regime_diagnosis",
                 "research_direction": "old-direction", "design": {"experiment_type": "robustness_falsification",
                 "source_finding": {"task_id": "v2-research"}}}
    assert not any(row["experiment_type"] == "robustness_falsification"
                   for row in engine.propose(history + [completed], knowledge))


def test_critic_reject_without_low_group_count_does_not_trigger_low_count_opportunity():
    row = _finding()
    row["independent_evaluation"]["checks"]["failure_conditions"]["verdict"] = "pass"
    assert not ResearchOpportunityEngineV3().propose([row], [])
    row = _finding()
    row["independent_evaluation"]["checks"]["failure_conditions"]["reasons"] = None
    assert not ResearchOpportunityEngineV3().propose([row], [])
    row = _finding()
    row["independent_evaluation"]["checks"]["failure_conditions"]["verdict"] = "fail"
    row["result"]["result"]["sh.510300"]["high_count"] = "2"
    assert not ResearchOpportunityEngineV3().propose([row], [])
    row = _finding()
    for group in row["result"]["result"].values():
        group["high_count"], group["low_count"] = 3, 3
    assert not ResearchOpportunityEngineV3().propose([row], [])


def _plan_hash(plan):
    payload = (json.dumps(plan, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n").encode()
    return hashlib.sha256(payload).hexdigest()


def _bars(start: str, n: int, symbol: str):
    origin = date.fromisoformat(start)
    rows = []
    for i in range(n):
        close = 10 + i * 0.01 + (i % 7) * 0.002
        rows.append({"date": (origin + timedelta(days=i)).isoformat(), "symbol": symbol,
                     "open": close, "high": close + 0.1, "low": close - 0.1,
                     "close": close, "volume": 1000})
    return rows


@pytest.fixture
def source_data():
    data, evidence = {}, {}
    for symbol in ("sh.510300", "sh.510500"):
        data[symbol] = _bars("2018-01-01", 250, symbol) + _bars("2023-01-01", 250, symbol)
        evidence[symbol] = {"raw_sha256": "a64a1cab8c7281fffbb7a2488be6fb8c62c4ee66ea85163f0812e0764974e2b8" if symbol.endswith("510300")
                            else "41d27d0e52fbe251ac060491a889a594954750f0dfe81def23a467fcfbd22458"}
    return data, evidence


@pytest.mark.parametrize("experiment_type,samples", [(key, spec["min_diagnostic_bars"])
                                                       for key, spec in EXPERIMENTS.items()])
def test_all_five_typed_experiment_adapters_freeze_and_execute(experiment_type, samples, source_data, tmp_path):
    data, evidence = source_data
    for symbol in data:
        train = [row for row in data[symbol] if row["date"].startswith("2018-")]
        validation = [row for row in data[symbol] if row["date"].startswith("2023-")]
        if len(validation) < samples:
            data[symbol] = train + _bars("2023-01-01", samples, symbol)
    candidate = {"id": f"direction-{experiment_type}", "kind": "research_experiment_v3",
                 "experiment_type": experiment_type,
                 "task_kind": EXPERIMENTS[experiment_type]["task_kind"],
                 "scope": {"symbols": ["sh.510300", "sh.510500"], "windows": WINDOWS},
                 "hypothesis": {"statement": "fixed review claim", "mechanism": "predeclared mechanism",
                                "falsification": "predeclared falsifier", "metrics": ["n"],
                                "evidence_sources": ["fixture"]},
                 "availability_counts": {"sh.510300": 10, "sh.510500": 10}}
    permission = Permit()
    with patch("marketlab.research_experiments_v3.read_consent", return_value=(b"consent", {})), \
         patch("marketlab.research_experiments_v3.load_etfs", return_value=(data, evidence)):
        plan = design_experiment(candidate, permission, tmp_path)
        assert plan["plan_status"] == "frozen"
        assert plan["data_availability"]["counts"]["sh.510300"]["diagnostic"] >= samples
        raw = run_frozen_experiment(plan, tmp_path, permission)
    review = evaluate_experiment_v3(plan, raw, {"plan_sha256": _plan_hash(plan)}, plan["permission"], [])
    assert review["checks"]["hypothesis_alignment"]["verdict"] != "fail"
    assert "statistical_power" in review["checks"]
    if experiment_type != "robustness_falsification":
        assert not any("event intervals" in claim for claim in review["allowed_claims"])
    assert review["a8_attribution"]["independent_evidence"] is False
    assert raw["resource_use"]["trials"] == EXPERIMENTS[experiment_type]["max_trials"]
    assert raw["resource_use"]["input_bars"] <= plan["resource_budget"]["max_input_bars"]
    assert raw["data_fingerprints"] == plan["data_availability"]["raw_sha256"]
    assert raw["projected_fingerprints"] == plan["data_availability"]["projected_sha256"]


def test_experiment_rejects_unknown_method_and_scope_before_data_load(source_data, tmp_path):
    candidate = {"id": "bad", "kind": "research_experiment_v3", "experiment_type": "eval_generated_code",
                 "task_kind": "validation_regime_diagnosis",
                 "scope": {"symbols": ["sh.510300", "sh.510500"], "windows": WINDOWS}}
    with patch("marketlab.research_experiments_v3.load_etfs", side_effect=AssertionError("must not load data")):
        with pytest.raises(ValueError, match="unknown or invalid"):
            design_experiment(candidate, Permit(), tmp_path)


def test_v3_critic_distinguishes_descriptive_overlap_from_underpowered_original_claim(source_data, tmp_path):
    data, evidence = source_data
    candidate = {"id": "overlap", "kind": "research_experiment_v3",
                 "experiment_type": "robustness_falsification", "task_kind": "validation_regime_diagnosis",
                 "scope": {"symbols": ["sh.510300", "sh.510500"], "windows": WINDOWS},
                 "hypothesis": {"statement": "event intervals overlap", "mechanism": "shared windows",
                                "falsification": "zero overlap", "metrics": ["event_count"],
                                "evidence_sources": ["v2"]},
                 "source_finding": {"counts": {"sh.510300": {"high": 2, "low": 7},
                                                 "sh.510500": {"high": 0, "low": 13}}},
                 "availability_counts": {"sh.510300": 9, "sh.510500": 13}}
    with patch("marketlab.research_experiments_v3.read_consent", return_value=(b"consent", {})), \
         patch("marketlab.research_experiments_v3.load_etfs", return_value=(data, evidence)):
        plan = design_experiment(candidate, Permit(), tmp_path)
        raw = run_frozen_experiment(plan, tmp_path, Permit())
    critic = evaluate_experiment_v3(plan, raw, {"plan_sha256": _plan_hash(plan)}, plan["permission"], [])
    assert critic["status"] == "review_only"
    assert critic["conclusion"] == "evidence_insufficient_for_regime_effect"
    assert critic["checks"]["overlap_dependence"]["verdict"] == "caution"
    assert critic["a8_attribution"]["independent_evidence"] is False
    if critic["conclusion"] == "hypothesis_refuted_descriptively":
        assert not any("overlap" in claim and "overlap claim is refuted" not in claim
                       for claim in critic["allowed_claims"])
    for malformed in (None, {**raw["resource_use"], "input_bars": -1},
                      {**raw["resource_use"], "elapsed_seconds": -0.01}):
        review = evaluate_experiment_v3(plan, {**raw, "resource_use": malformed},
                                         {"plan_sha256": _plan_hash(plan)}, plan["permission"], [])
        assert review["checks"]["multiplicity_resources"]["verdict"] == "fail"
    wrong_provenance = evaluate_experiment_v3(plan, raw, {"plan_sha256": "b" * 64}, plan["permission"], [])
    assert wrong_provenance["checks"]["data_quality"]["verdict"] == "fail"
    broken = dict(raw, dependency="false_label")
    assert evaluate_experiment_v3(plan, broken, {"plan_sha256": _plan_hash(plan)}, plan["permission"], [])["checks"][
        "overlap_dependence"]["verdict"] == "fail"


def test_v3_bootstrap_reads_prior_memory_without_mutating_it(tmp_path):
    v2 = tmp_path / "v2"
    v2.mkdir()
    source = ResearchMemory(v2 / "memory.sqlite3")
    record = {"data_version": "v2", "source": "local", "hypothesis": {}, "design": {},
              "parameters": {}, "result": {}, "independent_evaluation": {}, "failure_reason": None,
              "recommendations": [], "code_fingerprints": {}, "data_fingerprints": {}, "permission": {}}
    source.save("old", "validation", record)
    source.remember("theory", "paper", {"source": "doi", "claim": "method", "status": "unverified"})
    before = (v2 / "memory.sqlite3").read_bytes()
    copied = ResearchMemory(tmp_path / "v3.sqlite3")
    _bootstrap_v2(copied, v2)
    assert (v2 / "memory.sqlite3").read_bytes() == before
    assert copied.history()[0]["task_id"] == "old"
    assert copied.recall("theory")[0]["signature"] == "paper"


def test_restart_deduplicates_completed_source_without_reexecuting(tmp_path):
    from marketlab.research_orchestrator import Store

    v2_state, state = tmp_path / "v2", tmp_path / "v3"
    v2_state.mkdir()
    v2_memory = ResearchMemory(v2_state / "memory.sqlite3")
    finding = _finding()
    record = {"data_version": "v2", "source": "local", "hypothesis": {}, "design": {},
              "parameters": {}, "result": finding["result"],
              "independent_evaluation": finding["independent_evaluation"], "failure_reason": "count floor",
              "recommendations": [], "code_fingerprints": {}, "data_fingerprints": {}, "permission": {},
              "raw_result_sha256": finding["raw_result_sha256"], "critic_sha256": finding["critic_sha256"]}
    v2_memory.save(finding["task_id"], finding["kind"], record)
    manager = Permit()
    manager.check = lambda task: manager.decision
    plan_factory = lambda candidate, current, root: {
        "permission": current.check({"name": candidate["task_kind"], "payload": candidate["scope"]}),
        "data_availability": {"raw_sha256": {"sh.510300": "a" * 64},
                              "projected_sha256": {"sh.510300": "b" * 64}},
        "code_fingerprint": "c" * 64}
    with patch("marketlab.autonomous_research_v3.PermissionManager", return_value=manager), \
         patch("marketlab.autonomous_research_v3.design_experiment", side_effect=plan_factory), \
         patch("marketlab.autonomous_research_v3._save_experiment", return_value={"ok": True}) as execute:
        first = tick(state, tmp_path / "unused-data", v2_state=v2_state)
        second = tick(state, tmp_path / "unused-data", v2_state=v2_state)
    research_tasks = [task for task in Store(state / "queue.sqlite3").list_tasks()
                      if task["name"] == "validation_regime_diagnosis"]
    assert first["status"] == "executed"
    assert second["status"] == "waiting_no_eligible_task"
    assert execute.call_count == 1
    assert len(research_tasks) == 1 and research_tasks[0]["status"] == "completed"
    assert research_tasks[0]["attempts"] == 1


def test_blocked_permission_candidate_retries_with_new_frozen_identity(tmp_path):
    from marketlab.research_orchestrator import Store

    v2_state, state = tmp_path / "v2", tmp_path / "v3"
    v2_state.mkdir()
    finding = _finding()
    ResearchMemory(v2_state / "memory.sqlite3").save(finding["task_id"], finding["kind"], {
        "data_version": "v2", "source": "local", "hypothesis": {}, "design": {},
        "parameters": {}, "result": finding["result"],
        "independent_evaluation": finding["independent_evaluation"], "failure_reason": "count floor",
        "recommendations": [], "code_fingerprints": {}, "data_fingerprints": {}, "permission": {},
        "raw_result_sha256": finding["raw_result_sha256"], "critic_sha256": finding["critic_sha256"]})
    manager = Permit()
    manager.decision = {**manager.decision, "allowed": False, "reason": "consent temporarily unavailable"}
    plan_factory = lambda candidate, current, root: {
        "permission": current.decision,
        "data_availability": {"raw_sha256": {"sh.510300": "a" * 64},
                              "projected_sha256": {"sh.510300": "b" * 64}},
        "code_fingerprint": "c" * 64}
    with patch("marketlab.autonomous_research_v3.PermissionManager", return_value=manager), \
         patch("marketlab.autonomous_research_v3.design_experiment", side_effect=plan_factory), \
         patch("marketlab.autonomous_research_v3._save_experiment", return_value={"ok": True}):
        denied = tick(state, tmp_path / "unused", v2_state=v2_state)
        manager.decision = {**manager.decision, "allowed": True, "reason": "consent restored"}
        recovered = tick(state, tmp_path / "unused", v2_state=v2_state)
    tasks = [task for task in Store(state / "queue.sqlite3").list_tasks()
             if task["payload"].get("candidate", {}).get("experiment_type") == "robustness_falsification"]
    assert denied["status"] == "waiting_no_eligible_task"
    assert recovered["status"] == "executed"
    assert len(tasks) == 2
    assert {task["status"] for task in tasks} == {"blocked", "completed"}
    assert len({task["idempotency_key"] for task in tasks}) == 2


def test_v3_state_rejects_parent_or_child_of_v2_state_before_creation(tmp_path):
    v2_state = tmp_path / "v2"
    v2_state.mkdir()
    nested = v2_state / "nested-v3"
    with pytest.raises(ValueError, match="separate from the V2"):
        tick(nested, v2_state=v2_state)
    with pytest.raises(ValueError, match="separate from the V2"):
        tick(tmp_path, v2_state=v2_state)
    with pytest.raises(ValueError, match="separate from the V2"):
        tick(v2_state, v2_state=v2_state)
    assert not nested.exists()


def test_service_stop_is_observed_while_waiting_between_ticks(tmp_path):
    controls = iter(["running", "paused", "running", "stopped"])
    with patch("marketlab.autonomous_research_v3.tick", return_value={"control": "running"}) as run_tick, \
         patch("marketlab.autonomous_research_v3._control", side_effect=lambda _: next(controls)), \
         patch("marketlab.autonomous_research_v3.time.sleep"):
        assert serve(tmp_path, interval_seconds=1) == "stopped"
    assert run_tick.call_count == 3
