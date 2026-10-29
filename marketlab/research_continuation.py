"""Artifact-only V4 method review; never opens market data or runs optimization."""
from __future__ import annotations

from collections import Counter
from contextlib import closing
from statistics import median
import hashlib
import json
from pathlib import Path

from .research_memory import ResearchMemory
from .research_permissions import DEFAULT_CONSENT, PermissionManager
from .strategy_optimization_v4 import DEFAULT_GRANT, DEFAULT_STATE, TASK_KIND, _validate_state_path

REVIEW_KIND = "execution_reliability"


def _digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _identity(value: dict) -> str:
    return _digest(json.dumps(value, sort_keys=True, allow_nan=False).encode())


def prepare_review(state: Path = DEFAULT_STATE, *, manager=None) -> dict:
    """Read each frozen artifact once, bind the compact review payload to its hashes."""
    state = _validate_state_path(Path(state))
    if not (state / "queue.sqlite3").is_file() or not (state / "memory.sqlite3").is_file():
        raise ValueError("continuation requires the existing V4 Registry and Memory")
    raw = (state / "plan.json").read_bytes()
    plan_hash, plan = _digest(raw), json.loads(raw)
    result_path = state / "experiments" / plan_hash[:16] / "raw_result.json"
    raw = result_path.read_bytes()
    result_hash, result = _digest(raw), json.loads(raw)
    if result.get("plan_sha256") != plan_hash:
        raise ValueError("result does not belong to the frozen V4 plan")
    specs, results = plan["candidates"], result["candidates"]
    ids = [item["candidate_id"] for item in specs]
    if (plan.get("schema_version") != 4 or len(ids) != 72 or len(set(ids)) != 72
            or len(results) != 72 or set(ids) != {item["candidate_id"] for item in results}):
        raise ValueError("review requires the complete frozen 72-candidate V4 search")
    by_id = {item["candidate_id"]: item for item in specs}
    if any(item["parameters"] != by_id[item["candidate_id"]]["parameters"] for item in results):
        raise ValueError("result candidate differs from frozen plan")
    baseline_parameters = {"structure": "breakout_only", "entry_lookback": 20,
                           "exit_lookback": 10, "max_holding_days": 20,
                           "trend_lookback": 0, "volatility_lookback": 0,
                           "max_annualized_volatility": None}
    result_by_id = {item["candidate_id"]: item for item in results}
    baseline = result_by_id.get(result.get("baseline_candidate_id"))
    selected = result_by_id.get(result.get("selected_candidate_id"))
    if (baseline is None or baseline["parameters"] != baseline_parameters
            or result.get("baseline") != baseline or selected is None
            or result.get("selected") != selected):
        raise ValueError("result baseline or selected candidate binding differs from frozen V4")
    manager = manager or PermissionManager(DEFAULT_GRANT, DEFAULT_CONSENT)
    try:
        decision = manager.check({"name": TASK_KIND, "payload": plan["scope"]})
        grant = json.loads(manager.grant_path.read_bytes())
        if not isinstance(grant, dict):
            raise ValueError("research authorization must be an object")
        windows = grant.get("permitted_windows", [])
        if (not isinstance(windows, list) or any(not isinstance(window, list)
                or len(window) != 2 or any(not isinstance(day, str) for day in window)
                for window in windows)):
            raise ValueError("invalid research authorization windows")
    except (ValueError, OSError) as exc:
        decision = {"allowed": False, "reason": "market_policy_unavailable_or_invalid",
                    "original_exception": {"type": type(exc).__name__, "message": str(exc)}}
        windows = []
    # A grant's date coverage is not evidence that a window is unseen or locally usable.
    development = plan["windows"]["development"]
    independent = [window for window in windows
                   if window[1] < development[0] or window[0] > development[1]]
    return {
        "review_version": 1, "plan_sha256": plan_hash, "raw_result_sha256": result_hash,
        "source": str(result_path), "scope": plan["scope"],
        "permission": decision,
        "window_assessment": {
            "grant_windows": windows,
            "authorized_windows": windows if decision.get("allowed") else [],
            "outside_development_grant_windows": independent,
            "new_search_authorized": False,
            "independent_new_window_verified": False,
            "reason": "No artifact establishes an authorized, untouched, quality-cleared independent window; consent date coverage alone is insufficient.",
            "data_metadata": result.get("data_evidence", {}),
            "excluded": plan["windows"].get("excluded", []),
        },
        "candidates": [{"candidate_id": item["candidate_id"], "parameters": item["parameters"],
                        "acceptance": item["acceptance"], "failure_reasons": item["failure_reasons"]}
                       for item in results],
        "baseline_parameters": result["baseline"]["parameters"],
        "selected_candidate_id": result["selected_candidate_id"],
        "selection_reason": result["selection_reason"],
        "selection_contract": plan["selection"],
        "code_fingerprints": {**plan["code_fingerprints"],
                              "method_review_sha256": _digest(Path(__file__).read_bytes())},
        "data_fingerprints": plan["data_sha256"],
    }


def analyze_review(payload: dict) -> dict:
    """Compute rejection attribution and explicit structural overlap, not performance."""
    candidates = payload["candidates"]
    failures = Counter(reason for item in candidates for reason in item["failure_reasons"])
    families = {}
    for item in candidates:
        family = families.setdefault(item["parameters"]["structure"], Counter())
        family[item["acceptance"]] += 1
    proposed = {**payload["baseline_parameters"], "structure": "breakout_retest_reclaim"}
    exact = sum(item["parameters"] == proposed for item in candidates)
    structural = sum(item["parameters"]["structure"] == proposed["structure"] for item in candidates)
    shared = {key: value for key, value in proposed.items() if key != "structure"}
    shared_matches = sum(all(item["parameters"].get(key) == value for key, value in shared.items())
                         for item in candidates)
    prerequisites = [
        "Obtain explicit new research authorization for task, symbols, development window and finite search budget; existing V4 budget is exhausted.",
        "Register and freeze retest/reclaim event ordering, reference price, tolerance, expiry, next-bar execution, exits, risk and costs before any new performance evaluation.",
        "Implement causal signal logic and synthetic no-lookahead/fill tests; this review does not implement or validate the candidate.",
        "Document local development data provenance, integrity, adjustment/distributions, calendar, warm-up and sufficient per-symbol trades; no CSV was inspected in this review.",
        "Separately authorize and attest an untouched independent evaluation window; development folds are not OOS; 2022 stays excluded, 2023 diagnostic only, 2024-2025 revealed and forbidden for selection.",
        "Preserve the frozen V4 artifacts and acceptance gates; predeclare any new protocol separately, with baseline, multiple-testing budget and falsification criteria.",
    ]
    hypothesis = {
        "id": "breakout_retest_reclaim-v1-unvalidated",
        "status": "untested_structural_hypothesis_not_optimized",
        "parameters": proposed,
        "claim": "After a breakout, require a later retest and reclaim of the prior breakout level before next-bar entry; this may reduce whipsaw/cost at the expense of participation and sample size.",
        "failure_link": {"observed_gate_failures": dict(sorted(failures.items())),
                         "dominant_failure": failures.most_common(1)[0][0] if failures else None,
                         "interpretation": "Test a causal event-confirmed entry rather than more neighbors of the exhausted grid; event timing may improve stability but adds complexity and may worsen participation. Aggregate gate failures do not establish whipsaw as a cause."},
        "falsification": "Reject if a separately preregistered causal implementation fails unchanged baseline-relative return/drawdown/stability and sample-size gates after costs, or fails untouched independent evaluation.",
        "overlap": {"denominator": len(candidates), "exact_parameter_matches": exact,
                    "exact_parameter_overlap_rate": exact / len(candidates),
                    "same_structure_matches": structural,
                    "same_structure_overlap_rate": structural / len(candidates),
                    "shared_nonstructure_parameter_matches": shared_matches,
                    "shared_nonstructure_parameter_overlap_rate": shared_matches / len(candidates),
                    "judgment": "Structurally absent from frozen candidates; shares breakout lineage, so zero exact overlap is not proof of statistical independence or edge."},
        "strict_preconditions": prerequisites,
    }
    return {
        "evidence_kind": "method_review", "status": "method_review_completed",
        "execution": {"operations": ["method_review"], "evidence_kind": "method_review"},
        "optimization_performed": False, "market_data_read": False, "backtest_count": 0,
        "independent_evaluation": False,
        "plan_sha256": payload["plan_sha256"], "raw_result_sha256": payload["raw_result_sha256"],
        "permission": payload["permission"], "window_assessment": payload["window_assessment"],
        "analysis": {"candidate_count": len(candidates),
                     "acceptance_counts": dict(Counter(item["acceptance"] for item in candidates)),
                     "failure_reason_counts": dict(sorted(failures.items())),
                     "family_acceptance_counts": {key: dict(value) for key, value in families.items()},
                     "selected_candidate_id": payload["selected_candidate_id"],
                     "selection_reason": payload["selection_reason"],
                     "causal_attribution": "Counts describe frozen gate failures, not causal identification; no trade-path analysis or new performance estimate was performed.",
                     "new_hypothesis": hypothesis},
        "cannot_validate": ["New candidate returns, drawdown, cost, turnover, robustness and trade count",
                            "Independent OOS performance or statistical independence",
                            "Uninspected data availability/quality and retest implementation correctness"],
        "next_action": "method_review_only_no_search_wait_for_prerequisites",
    }


def review_key(payload: dict) -> str:
    return "execution-reliability:" + _identity(payload)


def execute_review(state: Path, payload: dict) -> dict:
    """Lead's contracted Store handler; append only new method-review memory."""
    state = _validate_state_path(Path(state))
    if not (state / "memory.sqlite3").is_file():
        raise ValueError("existing V4 Memory required")
    if payload.get("review_version") != 1:
        raise ValueError("unsupported artifact-only review")
    result = analyze_review(payload)
    signature = review_key(payload)
    memory = ResearchMemory(state / "memory.sqlite3")
    memory.save(signature, REVIEW_KIND, {
        "data_version": "existing-v4-artifacts-only", "source": payload["source"],
        "hypothesis": result["analysis"]["new_hypothesis"],
        "design": {"mode": "method_review", "selection_contract": payload["selection_contract"]},
        "parameters": {}, "result": result,
        "independent_evaluation": {"status": "not_performed"},
        "failure_reason": result["analysis"]["failure_reason_counts"],
        "recommendations": result["analysis"]["new_hypothesis"]["strict_preconditions"],
        "code_fingerprints": payload["code_fingerprints"],
        "data_fingerprints": payload["data_fingerprints"], "permission": payload["permission"],
    })
    memory.remember("experience", signature, {
        "source": payload["source"], "claim": result["analysis"],
        "status": "method_review_only_not_optimization",
    })
    return result


def design_mechanism_research():
    """Execute evidence analysis and causal code checks; freeze a proposal, not search permission."""
    from .data_authorization import read_consent
    from .research_director_v2 import ResearchDirectorV2
    from .research_mechanisms import SPECS, verify_causality
    from .research_orchestrator import Store
    from .storage import StorageManager, connect_database, database_path
    from .strategy_registry import StrategyRegistry
    from . import strategy_optimization_v4 as optimizer

    storage = StorageManager()
    registry, memory = StrategyRegistry(storage.queue_path), ResearchMemory(storage.memory_path)
    decision = ResearchDirectorV2().resume_registry(registry, memory)
    entries = [s for s in registry.list() if s.get("provenance", {}).get("memory_association") == "verified"]
    baseline = next(s for s in entries if s["status"] == "BASELINE")
    rejected = [s for s in entries if s["status"] == "REJECTED"]
    names = {"mean development-fold return below baseline": "return",
             "worst-fold drawdown worse than baseline": "drawdown",
             "parameter-neighborhood sensitivity worse than baseline": "sensitivity"}
    exclusive = Counter("+".join(sorted(names.get(r, r) for r in s["rejection_reasons"])) for s in rejected)
    families = {}
    for family in sorted({s["parameters"]["structure"] for s in rejected}):
        rows = [s["raw_result"] for s in rejected if s["parameters"]["structure"] == family]
        families[family] = {"count": len(rows), **{field: median(s[field] for s in rows) for field in
                           ("mean_fold_return", "worst_fold_drawdown", "neighbor_sensitivity", "total_cost", "round_trips")},
                           "neighbor_counts": sorted({s["neighbor_count"] for s in rows})}
    prior = {}
    for namespace in ("autonomous_research_v2_validation_20261024", "autonomous_research_v3_validation_20261025"):
        path = database_path(optimizer.ROOT / "runs" / namespace / "memory.sqlite3")
        with closing(connect_database(path, mode="ro")) as db:
            for task_id, raw in db.execute("SELECT task_id,record FROM research"):
                record = json.loads(raw)
                if task_id in {"bde3568897ae3598088c", "fb6652afad56113d05d893e8"}:
                    prior[task_id] = {"record_sha256": _digest(raw.encode()),
                                      "result": record["result"], "critic": record["independent_evaluation"]}
    analysis = {"rejected": len(rejected), "gate_incidences": decision["evidence"]["rejection_reason_counts"],
        "mutually_exclusive_failures": dict(sorted(exclusive.items())), "families": families,
        "lower_total_cost_than_baseline": sum(s["raw_result"]["total_cost"] < baseline["raw_result"]["total_cost"] for s in rejected),
        "return_and_drawdown_pass_but_sensitivity_fail": sum(set(s["rejection_reasons"]) ==
            {"parameter-neighborhood sensitivity worse than baseline"} for s in rejected),
        "baseline_neighbors": baseline["raw_result"]["neighbor_count"],
        "baseline_sensitivity": baseline["raw_result"]["neighbor_sensitivity"],
        "structural_limits": ["Every family shares close-breakout entry; filters change participation and risk, not the underlying entry event.",
            "Maximum absolute neighbor deviation compares 3 versus 4/5 neighbors across families; this motivates a separate fixed-mechanism protocol, not changing V4 gates.",
            "Prior volatility explanation failed group-size/sign checks; overlap audit did not establish a causal regime effect.",
            "Costs are lower in all rejected candidates; cost-only causality is not established.",
            "No verified transaction-path causal attribution or independent OOS inference from aggregate folds."],
        "prior_research": prior}
    verification = verify_causality()
    if verification.get("status") != "passed":
        raise ValueError("mechanism causal signal verification failed")
    _, consent = read_consent(DEFAULT_CONSENT)
    permission = optimizer._permission(PermissionManager(DEFAULT_GRANT, DEFAULT_CONSENT))
    plan_path = Path(baseline["provenance"]["plan_path"])
    old_plan = json.loads(plan_path.read_bytes())
    result = json.loads(Path(baseline["provenance"]["result_path"]).read_bytes())
    data_feasibility = {"operator_consent_valid": True, "consent_until_exclusive": consent["retention_until"],
        "existing_task_scope_allowed": permission["decision"]["allowed"],
        "scope": old_plan["scope"], "historical_metadata": result["data_evidence"],
        "fresh_market_csv_read": False, "new_search_authorized": False,
        "warmup": "2018 only; require >=120 prior observations and >=6 calendar months before each fold at execution",
        "development_feasible_after_new_budget": True, "independent_validation_feasible": False,
        "excluded": old_plan["windows"]["excluded"],
        "limitation": "Fresh integrity/coverage checks occur inside the authorized executor before metrics; metadata is not a newly certified data source."}
    explanations = {
        "breakout_retest_reclaim": {
            "novelty": "Operationalizes an existing untested Memory hypothesis; not a new discovery.",
            "hypothesis": "Delayed retest/reclaim confirmation may reduce transient breakout entries without surrendering too much participation.",
            "environment": "Persistent trends with an orderly retest; likely misses straight-line rallies.",
            "risk": "Late participation, missed rallies, sparse trades and clustered false confirmations."},
        "range_downside_reclaim": {
            "novelty": "New range mean-reversion entry, not a breakout parameter neighbor.",
            "hypothesis": "In a flat trailing regime, a failed downside break followed by reclaim may exploit reversion rather than chase upside continuation.",
            "environment": "Range-bound market; reject extrapolation into persistent declines.",
            "risk": "Falling-knife exposure, regime misclassification and dividend-related raw-price discontinuities."},
        "momentum_hysteresis": {
            "novelty": "New return-state persistence/hysteresis entry; replaces the price-channel trigger.",
            "hypothesis": "Persistent positive return-state entry with rearm hysteresis may retain trend participation while reducing repeated threshold crossings.",
            "environment": "Sustained directional markets; weak under rapid reversals or oscillation.",
            "risk": "Delayed entry, rearm lockout and missed reentries after time exits."}}
    candidates = []
    for spec in SPECS:
        explanation = explanations[spec["name"]]
        candidates.append({**spec, **explanation,
            "risk_contract": {"role": "A7", "long_only": True, "leverage": False, "max_exposure_fraction": 0.95,
                "reserve_ratio": 0.05, "exit_lookback": 10, "max_holding_days": 20, "lot_size": 100,
                "t_plus_one": True, "worst_fold_drawdown_ceiling": 0.20, "risk_flags": [explanation["risk"]],
                "stop": "Stop this candidate on numerical/data/causality failure; continue other independently valid candidates."},
            "evaluation_contract": {"role": "A8", "minimum_round_trips_per_symbol": 3,
                "minimum_round_trips_per_fold": 1, "primary": "Base-scenario mean fold price return >= baseline and worst-fold drawdown <= baseline; at least two strict improvements among return/drawdown/cost/turnover.",
                "robustness": "All three fixed scenarios must satisfy drawdown ceiling and baseline-relative return/drawdown non-inferiority; no selecting the best scenario.",
                "effective_sample": "Report nonoverlapping trade episodes and per-fold counts; correlated ETFs/folds are not independent experiments.",
                "multiplicity": "Three mechanism hypotheses; no significance claim without a prespecified dependence-aware correction and untouched validation.",
                "falsification": "Reject economic support if any frozen performance/sample/risk/robustness gate fails; insufficient observations => inconclusive, never accepted.",
                "promotion": "At most development support / VALIDATION_PENDING; never a tradeability or independent-OOS certificate."}})
    proposal = {"kind": "mechanism_development_pilot", "status": "PROTOCOL_FROZEN_PENDING_SEARCH_AUTHORIZATION",
        "parent_strategy_id": baseline["strategy_id"], "parent_plan_sha256": baseline["provenance"]["plan_sha256"],
        "parent_raw_result_sha256": baseline["provenance"]["raw_result_sha256"],
        "evidence_analysis_sha256": _identity(analysis), "candidates": candidates,
        "data": data_feasibility, "data_sha256": old_plan["data_sha256"],
        "windows": {"warmup_only": ["2018-01-01", "2018-12-31"],
                    "development_folds": [[start, end] for _, start, end in optimizer.FOLDS],
                    "independent_oos": None, "account_reset": "100000 CNY independently per symbol-fold"},
        "scenarios": [{"id": "primary", "slippage_bps": 5, "extra_entry_delay_sessions": 0},
                      {"id": "cost_stress", "slippage_bps": 10, "extra_entry_delay_sessions": 0},
                      {"id": "entry_delay_stress", "slippage_bps": 5, "extra_entry_delay_sessions": 1}],
        "costs": {"commission_rate": 0.0003, "min_commission": 5.0, "lot_size": 100, "return_basis": "price_only"},
        "resource_budget_requested": {"new_mechanisms": 3, "parameter_settings_per_mechanism": 1,
            "new_backtest_cap": 72, "derivation": "(3 mechanisms + 1 baseline) * 3 scenarios * 2 ETFs * 3 folds",
            "max_seconds": 1800, "max_input_bars_per_symbol": 1200, "search_retries": 0},
        "old_budget": decision["budget"], "old_budget_reset": False,
        "execution": {"engine": "existing marketlab.backtest.run_backtest and strategy_optimization_v4 forward-fold path",
            "adapter_status": "CAUSAL_SIGNALS_IMPLEMENTED; engine adapter requires version-bound integration before any market run",
            "performance_runs": 0, "new_search_grant_required": True, "independent_window_required_for_development": False},
        "code_fingerprints": {"mechanism_sha256": _digest(Path(__file__).with_name("research_mechanisms.py").read_bytes()),
                              "design_sha256": _digest(Path(__file__).read_bytes())}}
    proposal_hash = _identity(proposal)
    destination = storage.root / "history/artifacts/mechanism_research" / proposal_hash[:20] / "plan.json"
    optimizer._immutable_json(destination, proposal)
    registered = []
    for candidate in candidates:
        strategy_id = "mechanism:" + _identity({"plan": proposal_hash, "name": candidate["name"]})[:20]
        record = {"strategy_id": strategy_id, "parent_strategy_id": baseline["strategy_id"],
            "hypothesis": {k: candidate[k] for k in ("hypothesis", "environment", "novelty")},
            "parameters": {**candidate["parameters"], "structure": candidate["name"]},
            "risk_contract": candidate["risk_contract"], "evaluation_contract": candidate["evaluation_contract"],
            "unavailable": ["candidate_performance", "independent_validation", "critic"],
            "provenance": {"plan_sha256": _digest(destination.read_bytes()), "plan_path": str(destination),
                "raw_result_sha256": proposal["parent_raw_result_sha256"],
                "raw_result_role": "parent_failure_evidence_only_not_new_candidate_performance",
                "candidate_result_sha256": None, "code_fingerprints": proposal["code_fingerprints"],
                "data_sha256": proposal["data_sha256"], "candidate_data_evaluated": False,
                "protocol_status": proposal["status"]}}
        registry.register(record)
        registered.append({"strategy_id": strategy_id, "mechanism": candidate["name"], "status": "CANDIDATE"})
    receipt = {"operation": "mechanism_research_design", "director": decision, "analysis": analysis,
        "synthetic_signal_verification": verification, "data_feasibility": data_feasibility,
        "proposal_path": str(destination), "proposal_sha256": _digest(destination.read_bytes()),
        "proposal": proposal, "registered_candidates": registered,
        "actual_new_market_backtests": 0, "performance_status": "BLOCKED_NEW_SEARCH_BUDGET",
        "independent_validation_status": "BLOCKED_UNTOUCHED_WINDOW"}
    key = "mechanism-research:" + proposal_hash
    memory.save(key, "mechanism_research_design", {"data_version": "frozen-v4-and-existing-memory-only",
        "source": baseline["provenance"], "hypothesis": [c["hypothesis"] for c in candidates],
        "design": proposal, "parameters": {}, "result": receipt,
        "independent_evaluation": {"status": "not_performed"}, "failure_reason": analysis,
        "recommendations": ["Request the single bounded development budget; independent evaluation remains separately blocked."],
        "code_fingerprints": proposal["code_fingerprints"], "data_fingerprints": proposal["data_sha256"],
        "permission": {"artifact_analysis_and_synthetic_code": "current_explicit_user_request", "new_market_search": False}})
    Store(storage.queue_path).save_evidence(key, receipt)
    return receipt
