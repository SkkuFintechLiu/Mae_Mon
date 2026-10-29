"""Resume the selected offline research task; market experiments remain permission-blocked."""
from __future__ import annotations

from collections import Counter
import hashlib
from pathlib import Path

from .execution_contract import OperationBlocked, digest
from .family_research import ROOT, SCOPE, _artifact, _contract, _save, analyze_existing, sha
from .research_memory import ResearchMemory
from .research_orchestrator import Store
from .research_permissions import DEFAULT_CONSENT, PermissionManager
from .storage import StorageManager
from .strategy_registry import StrategyRegistry
from . import strategy_optimization_v4 as v4

VOL = "volatility_state_prototype_build"
FREEZE = "volatility_state_experiment_freeze"
TREND = "trend_persistence_prototype_build"
REVIEW = "cross_family_causal_review"
TREND_FREEZE = "trend_persistence_experiment_freeze"
PREFIX = "risk-research:"


def _fingerprints():
    names = ("risk_research.py", "volatility_risk.py", "position_execution.py",
             "trend_persistence.py", "backtest.py", "corporate_actions.py", "family_research.py",
             "strategy_registry.py", "research_memory.py", "research_orchestrator.py",
             "research_permissions.py", "execution_contract.py", "trade_attribution.py",
             "nonbreakout_strategy.py", "family_backtest.py")
    return {name: sha(Path(__file__).with_name(name)) for name in names}


def _snapshot(directory, fingerprints):
    for name, expected in fingerprints.items():
        raw = Path(__file__).with_name(name).read_bytes()
        if hashlib.sha256(raw).hexdigest() != expected:
            raise ValueError("research implementation changed during operation")
        path = directory / "source" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            if path.is_symlink() or path.read_bytes() != raw:
                raise ValueError("immutable research source differs")
        else:
            with path.open("xb") as stream:
                stream.write(raw)


def _validated(result):
    if (result.get("passed") is not True or result.get("synthetic_only") is not True
            or type(result.get("market_backtest_count")) is not int or result["market_backtest_count"] != 0):
        raise ValueError("actual successful synthetic verification is required")
    return result


def _data_readiness(data_root, context):
    manager = PermissionManager(consent_path=DEFAULT_CONSENT)
    decision = manager.check({"name": "local_data_quality_review", "payload": SCOPE})
    result = {"permission": decision, "ready": False, "market_backtest_count": 0,
              "limits": context["knowledge_gaps"]}
    if not decision.get("allowed"):
        return {**result, "missing": ["effective local historical data permission"]}
    try:
        plan = _artifact(context["source"]["plan_path"], context["source"]["plan_sha256"])
        bars, evidence = v4._load_development_data(Path(data_root), manager, plan)
    except (ValueError, OSError) as exc:
        return {**result, "missing": [str(exc)]}
    return {**result, "ready": True, "missing": [],
            "coverage": {symbol: {**evidence[symbol], "year_rows": dict(Counter(
                bar["date"][:4] for bar in rows))} for symbol, rows in bars.items()},
            "use": "coverage and integrity only; no market bars passed to a backtest"}


def _register(storage, registry, family, module, verification, context, fingerprints):
    protocol = {"family": family, "spec": module.SPEC,
        "risk_contract": module.A7, "evaluation_contract": module.A8,
        "synthetic_verification": verification, "code_fingerprints": fingerprints,
        "historical_context_sha256": context["source"]["raw_result_sha256"],
        "data_sha256": context["source"]["data_sha256"],
        "market_backtests_authorized": 0, "independent_validation": False}
    directory = storage.root / "history/artifacts/risk_research" / digest(protocol)
    path = directory / "prototype.json"
    protocol_hash = v4._immutable_json(path, protocol)
    _snapshot(directory, fingerprints)
    strategy_id = family + ":" + protocol_hash[:20]
    registry.register({"strategy_id": strategy_id, "parent_strategy_id": None,
        "hypothesis": module.SPEC["hypothesis"], "parameters": module.SPEC,
        "risk_contract": module.A7, "evaluation_contract": module.A8,
        "provenance": {"plan_path": str(path), "plan_sha256": protocol_hash,
            "result_path": str(path), "raw_result_sha256": protocol_hash,
            "evidence_role": "synthetic_implementation_only_not_market_performance",
            "code_fingerprints": fingerprints, "data_sha256": context["source"]["data_sha256"]}})
    return {**verification, "strategy_id": strategy_id, "protocol_path": str(path),
            "protocol_sha256": protocol_hash, "strategy_family": family,
            "status": "PROTOTYPE_TESTED_MARKET_UNTESTED"}


def _freeze(storage, store, prototype, module, readiness, context, fingerprints):
    protocol = {"strategy_id": prototype["strategy_id"],
        "prototype_path": prototype["protocol_path"], "prototype_sha256": prototype["protocol_sha256"],
        "spec": module.SPEC, "risk_contract": module.A7, "evaluation_contract": module.A8,
        "implementation_ready": prototype["passed"], "data_readiness": readiness,
        "development_only": True, "independent_validation": False,
        "scope": SCOPE, "warmup_only": "2018", "folds": ["2019", "2020", "2021"],
        "excluded": ["2022", "2023", "2024", "2025"],
        "scenarios": {"primary": {"slippage_bps_per_side": 5, "execution_delay": 1},
            "cost_stress": {"slippage_bps_per_side": 10, "execution_delay": 1},
            "entry_delay_stress": {"slippage_bps_per_side": 5, "execution_delay": 2}},
        "adapter": {"entrypoint": module.__name__ + ".run_prototype",
            "scenario_dispatch": "volatility: config.slippage_bps and execution_delay apply equally to both arms; trend: scenario keyword; frozen SPEC declares entry-versus-all-order delay semantics"},
        "arms": ["prototype", "same_cap_fixed_exposure_control"],
        "budget": {"requested_paired_cells": 18, "requested_engine_calls": 36,
            "engine_calls_definition": "2 ETFs x 3 folds x 3 scenarios x 2 arms; controls are new calls, not free",
            "authorized_engine_calls": 0, "grid": False, "retry": False, "max_seconds": 1800},
        "fold_execution": "Reset cash per symbol/year/arm; prior bars warm indicators only; idle until evaluation_start; no bars after fold end; identical fees, delays and execution constraints for both arms",
        "required_ledger": ["signal_time", "fill_time", "exit_reason", "cost", "MFE", "MAE"] + (
            ["target_weight", "actual_weight", "risk_state", "adjustment_turnover", "adjustment_cost"]
            if prototype["strategy_family"] == "volatility_state" else []),
        "ledger_semantics": "Volatility logs FIFO position adjustments, not invented round trips; signal_date/date/reason/total_cost/mfe/mae/turnover are the execution-ledger aliases. Trend keeps enriched closed-trade ledgers for both explicit arms.",
        "failure_handling": "Numerical/causal/ledger violation invalidates; A7 hard risk failure rejects; insufficient state/episode/active-session observations or undefined ratios are INCONCLUSIVE, not support; all A8 gates in all scenarios required",
        "claims_ceiling": "DEVELOPMENT_SUPPORT; no baseline replacement, independent alpha or trading permission",
        "stop": ["authorization missing or revoked", "data/hash/contract change", "36 engine calls reached",
                 "uncertain prepared effect: reconcile, never replay", "lookahead or ledger error"],
        "old_budget_reset": False, "historical_trials": context["empirical"]["verified_trial_count"],
        "budget_evidence": {"policy_sha256": sha(ROOT / "config/optimization_policy.json"),
            "old_bound_hypothesis_cells_reserved": context["empirical"].get("policy_reserved"),
            "old_bound_hypothesis_cells_done": context["empirical"].get("policy_done"),
            "mean_reversion_cells_done": context["empirical"].get("family_done"),
            "new_budget_basis": "Current user explicitly authorizes offline implementation only; no new market budget"},
        "code_fingerprints": fingerprints, "data_sha256": context["source"]["data_sha256"],
        "authorization_checks_required_at_execution": ["task/protocol-bound new budget", "current local data rights", "unchanged code/data/protocol", "no paper/live/network"]}
    path = Path(prototype["protocol_path"]).with_name("experiment.json")
    protocol_hash = v4._immutable_json(path, protocol)
    kind = prototype["strategy_family"] + "_development_experiment"
    payload = {"strategy_id": prototype["strategy_id"], "protocol_path": str(path),
               "protocol_sha256": protocol_hash, "requested_engine_calls": 36, "authorized_engine_calls": 0}
    contract = {**_contract(storage, kind), "original_goal": "Separately authorized finite paired development experiment",
        "required_operations": ["optimization"], "authorization": {"basis": "NOT_GRANTED; request only"},
        "expected_outputs": [{"kind": "file", "path": str(path.with_name("market_result.json"))}],
        "assertions": [{"field": "backtest_count", "equals": 36}, {"field": "ledger_complete", "equals": True}],
        "resource_budget": {"max_operations": 36, "max_seconds": 1800}, "retry_safe": False}
    task = store.create(kind, payload, key=PREFIX + protocol_hash + ":market-budget",
                        max_attempts=1, contract=contract)
    if task["status"] == "ready":
        store.block_operation(task["id"], OperationBlocked("new_risk_family_budget_not_granted",
            "No additional market experiment budget; prototype and controls require36 new engine calls",
            state="BLOCKED_PERMISSION", target={"strategy_id": prototype["strategy_id"], "operation": kind},
            context=protocol_hash, retry_when="Explicit separate approval bound to this protocol and36-call budget; current data rights and executable adapter required"))
    task = store.get(task["id"])
    return {"strategy_id": prototype["strategy_id"], "protocol_path": str(path),
        "protocol_sha256": protocol_hash, "experiment_task_id": task["id"], "state": task["execution_state"],
        "requested_engine_calls": 36, "authorized_engine_calls": 0, "data_readiness": readiness,
        "implementation_ready": True, "market_backtest_count": 0,
        "status": "AWAITING_AUTHORIZATION" if readiness["ready"] else "DATA_GAP_AND_AWAITING_AUTHORIZATION"}


def _verify_retained_sources(task):
    result = task["result"]
    if "protocol_path" in result:
        _artifact(result["protocol_path"], result["protocol_sha256"])
        for name, expected in result["code_fingerprints"].items():
            snapshot = Path(result["protocol_path"]).parent / "source" / name
            if snapshot.is_symlink() or sha(snapshot) != expected:
                raise ValueError("retained research source snapshot changed")


def run_risk_research(*, data_root=v4.DEFAULT_DATA, max_tasks=4, storage=None):
    if type(max_tasks) is not int or not 1 <= max_tasks <= 8:
        raise ValueError("max_tasks must be in1..8")
    storage = storage or StorageManager()
    storage.verify()
    registry, memory, store = StrategyRegistry(storage.queue_path), ResearchMemory(storage.memory_path), Store(storage.queue_path)
    context = analyze_existing(registry, memory, store)
    from . import volatility_risk, trend_persistence
    fingerprints = _fingerprints()
    selected = [t for t in store.list_tasks() if t["name"] == VOL]
    if len(selected) != 1:
        raise ValueError("exactly one persisted selected volatility task required")
    selected = selected[0]
    if selected["payload"].get("market_backtests_authorized") != 0:
        raise ValueError("selected task must remain synthetic-only")
    if (selected["execution_state"] == "COMPLETED_VERIFIED"
            and selected["result"].get("code_fingerprints") != fingerprints):
        # A code upgrade cannot regenerate a frozen family, nor block independent learning.
        names = (VOL, FREEZE, TREND, REVIEW, TREND_FREEZE)
        retained = [t for t in store.list_tasks() if t["name"] in names]
        for prior in retained:
            if prior["execution_state"] == "COMPLETED_VERIFIED":
                _verify_retained_sources(prior)
            elif prior["status"] == "ready":
                store.block_operation(prior["id"], OperationBlocked("frozen_research_code_version",
                    "Frozen family code differs; no regeneration or continuation on a mixed version",
                    state="BLOCKED_DATA", target={"selected_task_id": selected["id"]},
                    context=digest(fingerprints), retry_when="Explicit version-bound continuation with frozen-source verification; do not replay old experiments"))
        receipt = {"operation": "offline_risk_code_version_boundary", "executed_now": 0,
                   "new_market_backtests": 0, "next_executable_task": None,
                   "frozen_sources_verified": True, "current_code_sha256": digest(fingerprints),
                   "selected_task_id": selected["id"], "status": "FROZEN_VERSION_NOT_REPLAYED"}
        memory.remember("experience", "risk-code-boundary:" + digest(receipt), {
            "source": {"selected_task_id": selected["id"]}, "claim": receipt,
            "status": "FROZEN_VERSION_NOT_REPLAYED"})
        return receipt
    identity = digest({"selected_task": selected["id"], "code": fingerprints})
    tasks = [selected]
    dependencies = {FREEZE: [0], TREND: [], REVIEW: [0, 2], TREND_FREEZE: [2]}
    for index, kind in enumerate((FREEZE, TREND, REVIEW, TREND_FREEZE)):
        parents = [tasks[i]["id"] for i in dependencies[kind]]
        tasks.append(store.create(kind, {"identity": identity}, key=PREFIX + identity + ":" + kind,
            depends_on=parents, priority=-1-index, max_attempts=1,
            contract=_contract(storage, kind, assertions=({"field": "passed", "equals": True},)), retry_safe=True))

    def execute(kind, _payload, _checkpoint):
        if _fingerprints() != fingerprints:
            raise ValueError("source changed during offline research")
        if kind in (VOL, TREND):
            module = volatility_risk if kind == VOL else trend_persistence
            family = "volatility_state" if kind == VOL else "time_series_trend"
            result = _register(storage, registry, family, module,
                _validated(module.verify_prototype()), context, fingerprints)
        elif kind in (FREEZE, TREND_FREEZE):
            parent = store.get(tasks[0 if kind == FREEZE else 2]["id"])["result"]
            module = volatility_risk if kind == FREEZE else trend_persistence
            result = {**_freeze(storage, store, parent, module,
                _data_readiness(data_root, context), context, fingerprints), "passed": True}
        elif kind == REVIEW:
            results = [store.get(tasks[i]["id"])["result"] for i in (0, 2)]
            for result in results:
                _validated(result)
                _artifact(result["protocol_path"], result["protocol_sha256"])
                candidate = registry.get(result["strategy_id"])
                if candidate["status"] != "CANDIDATE" or candidate["raw_result"] is not None:
                    raise ValueError("synthetic research incorrectly promoted to market support")
            result = {"passed": True, "synthetic_only": True, "market_backtest_count": 0,
                "reviewed_strategies": [r["strategy_id"] for r in results],
                "checks": ["independent_direction_and_position_modules", "both_actual_synthetic_receipts",
                           "hash_bound_sources", "no_synthetic_performance_promotion"],
                "finding": "Risk scaling is allocation, not directional alpha; trend continuation is not a breakout or a mean-reversion signal; neither synthetic result establishes market efficacy"}
        else:
            raise ValueError("unknown risk research task")
        result = {**result, "market_backtest_count": 0, "independent_validation": False,
                  "code_fingerprints": fingerprints,
                  "execution": {"operations": [kind], "evidence_kind": "offline_research_not_market_performance"}}
        _save(memory, PREFIX + identity + ":" + kind, kind, result, context, fingerprints)
        return result

    # Verify every retained receipt before resuming; a completed task never repairs itself by replay.
    for task in (store.get(t["id"]) for t in tasks):
        if task["execution_state"] == "COMPLETED_VERIFIED":
            result = task["result"]
            if result.get("code_fingerprints") != fingerprints:
                raise ValueError("completed research uses different code; do not silently regenerate")
            _verify_retained_sources(task)
    outcomes = store.run_pending({kind: execute for kind in (VOL, FREEZE, TREND, REVIEW, TREND_FREEZE)},
        max_tasks=max_tasks, worker="offline-risk-director", task_ids=[t["id"] for t in tasks],
        permission_callback=lambda task: {"allowed": task["name"] in (VOL, FREEZE, TREND, REVIEW, TREND_FREEZE)})
    owned = [store.get(t["id"]) for t in tasks]
    ready_ids = {t["id"] for t in store.ready()}
    next_task = next((t for t in owned if t["id"] in ready_ids), None)
    summary = {"operation": "offline_risk_and_trend_research", "historical_trials": context["empirical"]["verified_trial_count"],
        "new_market_backtests": 0, "executed_now": len(outcomes),
        "tasks": [{"id": t["id"], "name": t["name"], "state": t["execution_state"]} for t in owned],
        "volatility": owned[0]["result"], "volatility_experiment": owned[1]["result"],
        "trend": owned[2]["result"], "review": owned[3]["result"], "trend_experiment": owned[4]["result"],
        "next_executable_task": None if next_task is None else {"id": next_task["id"], "name": next_task["name"]},
        "scheduler_deployed": False, "independent_validation": False}
    store.save_evidence(PREFIX + identity + ":summary:" + digest(summary), summary)
    memory.remember("experience", PREFIX + digest(summary), {"source": {"task_ids": [t["id"] for t in owned]},
        "claim": summary, "status": "synthetic_implementation_only_market_budget_not_granted"})
    return summary
