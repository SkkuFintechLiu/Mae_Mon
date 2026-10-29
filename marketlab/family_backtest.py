"""Once-only18-cell mean-reversion development batch; grants live in the existing ledger."""
from __future__ import annotations

from contextlib import closing
import json
from pathlib import Path

from .data_authorization import read_consent
from .execution_contract import OperationBlocked, digest
from .family_research import SCOPE, _artifact, sha
from .optimization_evaluation import _summaries
from .research_memory import ResearchMemory
from .research_orchestrator import Store
from .research_permissions import AuthorizationLedger, DEFAULT_CONSENT, PermissionManager
from .storage import StorageManager, connect_database
from .strategy_registry import StrategyRegistry
from . import strategy_optimization_v4 as v4

ROOT = Path(__file__).resolve().parents[1]
STRATEGY_ID = "mean-reversion:b9a81bd75b223d537ae9"
PROTOCOL_SHA256 = "b9a81bd75b223d537ae9dd53017964652b0e8d69498bb9f78d8d39fb92e2b00f"
KIND = "family_development_backtest"
SCENARIOS = [{"id": "primary", "slippage_bps": 5, "extra_entry_delay_sessions": 0},
             {"id": "cost_stress", "slippage_bps": 10, "extra_entry_delay_sessions": 0},
             {"id": "entry_delay_stress", "slippage_bps": 5, "extra_entry_delay_sessions": 1}]


def ledger_request(storage, task, data_root):
    """Exact protocol/task identity prevents a new code hash from resetting this budget."""
    return {"authorization_id": "user-family18:" + PROTOCOL_SHA256,
        "project": str(storage.source_root), "source": "baostock", "operation": KIND,
        "purpose": "derived_historical_use", "paths": [str(Path(task["payload"]["protocol_path"]).parent), str(Path(data_root).resolve())],
        "scope": SCOPE}


def _protocol(storage, store, registry):
    tasks = [t for t in store.list_tasks() if t["name"] == KIND and t["payload"].get("strategy_id") == STRATEGY_ID]
    if len(tasks) != 1:
        raise ValueError("one existing registered18-cell task required; no replacement task or budget reset")
    task = tasks[0]
    payload = task["payload"]
    strategy = registry.get(STRATEGY_ID)
    if strategy is None or strategy["frozen_status"] != "CANDIDATE":
        raise ValueError("registered untested mean-reversion candidate required")
    protocol = _artifact(payload["protocol_path"], PROTOCOL_SHA256)
    from .nonbreakout_strategy import SPEC
    if (payload["protocol_sha256"] != PROTOCOL_SHA256 or payload["requested_cells"] != 18
            or strategy["provenance"]["plan_sha256"] != PROTOCOL_SHA256
            or strategy["parameters"] != protocol["spec"]
            or (task["execution_state"] != "COMPLETED_VERIFIED" and protocol["spec"] != SPEC)
            or strategy["risk_contract"] != protocol["family"]["risk_contract"]
            or strategy["evaluation_contract"] != protocol["family"]["evaluation_contract"]
            or protocol["requested_new_budget"] != {"cells": 18, "folds": ["2019", "2020", "2021"],
                "grid": False, "hypotheses": 1, "max_seconds": 1800, "no_other_windows": True,
                "retry": False, "scenarios": [s["id"] for s in SCENARIOS], "scope": SCOPE, "warmup_only": "2018"}):
        raise ValueError("registered rule or fixed18-cell protocol differs")
    for name in ("nonbreakout_strategy.py", "backtest.py"):
        # Cached evidence binds its retained source, not a later unrelated opt-in engine extension.
        path = (Path(payload["protocol_path"]).parent / "source" / name
                if task["execution_state"] == "COMPLETED_VERIFIED" else Path(__file__).with_name(name))
        if path.is_symlink() or sha(path) != protocol["code_fingerprints"][name]:
            raise ValueError("frozen prototype/engine changed; approval cannot authorize a replacement rule")
    return task, strategy, protocol


def _permission(storage, task, data_root):
    request = ledger_request(storage, task, data_root)
    ledger = AuthorizationLedger(storage.queue_path, require_existing=True)
    decision = ledger.check(request)
    if not decision.get("allowed"):
        return decision
    with closing(connect_database(storage.queue_path, mode="ro")) as db:
        row = db.execute("SELECT document FROM authorization_ledger WHERE authorization_id=?", (request["authorization_id"],)).fetchone()
    grant = json.loads(row[0])
    if (type(grant.get("max_backtests")) is not int or grant["max_backtests"] != 18
            or grant.get("protocol_sha256") != PROTOCOL_SHA256 or grant.get("task_id") != task["id"]
            or grant.get("no_grid_no_retry_no_retune") is not True):
        return {"allowed": False, "reason": "grant_not_bound_to_exact18_cell_task"}
    manager = PermissionManager(consent_path=DEFAULT_CONSENT)
    local = manager.check({"name": "local_data_quality_review", "payload": SCOPE})
    if not local.get("allowed"):
        return local
    _, consent = read_consent(DEFAULT_CONSENT)
    global_authorization = json.loads((ROOT / "config/research_authorization.json").read_bytes())
    if global_authorization.get("optimization") is not True or consent.get("optimization") is not True or consent.get("backtest") is not True:
        return {"allowed": False, "reason": "global_optimization_or_data_permission_denied"}
    return {**decision, "local_data_permission": local, "performance_use_permitted": True,
            "basis": "Operator local price-only consent; not independent supplier-rights or tradeability certification"}


def _counts(store, task_id):
    with closing(connect_database(store.path, mode="ro")) as db:
        rows = db.execute("SELECT state FROM execution_effects WHERE task_id=?", (task_id,)).fetchall()
    return {"reserved": len(rows), "done": sum(s == "done" for (s,) in rows),
            "uncertain": sum(s != "done" for (s,) in rows)}


def evaluate_cells(cells):
    """Frozen family A8: risk breaches reject; inadequate samples are inconclusive."""
    scenarios = _summaries(cells, "nonbreakout_mean_reversion", candidate=True)
    risk, samples, profit = [], [], []
    for name, row in scenarios.items():
        if row["worst_fold_drawdown"] > .10:
            risk.append(name + ": worst-fold drawdown exceeds10%")
        if row["minimum_fold_round_trips"] < 1 or any(n < 3 for n in row["round_trips_by_symbol"].values()):
            samples.append(name + ": insufficient per-fold/per-symbol trades")
        if row["mean_fold_return"] <= 0:
            profit.append(name + ": nonpositive mean net fold return")
    return {"status": "REJECTED" if risk else "INCONCLUSIVE" if samples else "REJECTED" if profit else "DEVELOPMENT_SUPPORT",
            "reasons": risk + samples + profit, "scenarios": scenarios,
            "independent_validation": False, "winner_claim_permitted": False,
            "family_contract": "positive mean net fold return in every scenario; worst-fold DD<=10%; >=1 trade/fold and>=3/symbol",
            "sample_precedence": "Hard risk failure rejects; insufficient trades preclude efficacy conclusions even with a positive mean.",
            "multiplicity": "All prior540 development cells retained; no independence, p-value, winner or corrected-significance claim"}


def _cell(rows, scenario, symbol, year):
    from .mean_reversion_adapter import run_scenario
    from .trade_attribution import diagnose_pair
    bars = [b for b in rows if b["date"] <= year + "-12-31"]
    start, end = year + "-01-01", year + "-12-31"
    run = run_scenario(bars, scenario, start)
    equity = [r["equity"] for r in run["equity"] if start <= r["date"] <= end]
    if len(equity) < 3 or run["metrics"]["open_quantity"] != 0:
        raise ValueError("complete closed fold with observed equity required")
    trades = run["trades"]
    metrics = {"symbol": symbol, "fold": year, "validation_window": [start, end],
        "price_return": equity[-1] / 100000 - 1, "max_drawdown": run["metrics"]["max_drawdown"],
        "round_trips": len(trades), "total_cost": run["metrics"]["total_cost"],
        "total_commission": run["metrics"]["total_commission"], "total_slippage": run["metrics"]["total_slippage"],
        "gross_turnover": sum(t["quantity"] * (t["entry_reference_price"] + t["exit_reference_price"]) for t in trades) / 100000,
        "equity_observations": len(equity), "return_basis": "price_only"}
    cell = {"strategy_id": STRATEGY_ID, "mechanism": "nonbreakout_mean_reversion", "symbol": symbol,
        "fold": year, "scenario": scenario["id"], "metrics": metrics, "trades": trades,
        "execution": {"performed": True, "engine": "marketlab.backtest.run_backtest"},
        "performance_use_permitted": True, "signal_ledger": run["adapter"]["signal_ledger"]}
    empty = {**cell, "trades": []}
    cell["trade_ledger"] = diagnose_pair(bars, empty, cell)["trades"]["candidate"]
    for t in trades:
        capital = 100000 + sum(p["net_profit"] for p in trades if p["exit_date"] < t["entry_date"])
        if t["quantity"] % 100 or t["quantity"] * t["entry_price"] + t["entry_commission"] > .30 * capital + 1e-6:
            raise ValueError("fixed30% entry budget or ETF lot constraint violated")
    cell["ledger_complete"] = True
    return cell


def _persist(storage, receipt):
    StrategyRegistry(storage.queue_path).record_family_evaluation(STRATEGY_ID, receipt)
    key = "family-backtest:result:" + receipt["plan_sha256"]
    ResearchMemory(storage.memory_path).save(key, KIND, {
        "data_version": "local-baostock-price-only2018-2021", "source": receipt["raw_result_path"],
        "hypothesis": "Weak-trend negative deviation mean recovery, not a breakout variant",
        "design": {"protocol_sha256": PROTOCOL_SHA256, "max_backtests": 18},
        "parameters": receipt["spec"], "result": {**receipt, "strategy_family": "mean_reversion"},
        "independent_evaluation": {"status": "not_performed"}, "failure_reason": receipt["evaluation"]["reasons"],
        "recommendations": ["No retune/retry; examine failure mechanism and switch to a distinct authorized task"],
        "code_fingerprints": receipt["code_fingerprints"], "data_fingerprints": receipt["data_sha256"],
        "permission": receipt["permission"]})
    store = Store(storage.queue_path)
    store.save_evidence(key, receipt)
    next_task = store.create("volatility_state_prototype_build", {
        "objective": "Implement a non-directional volatility-risk allocation prototype using already causal-tested risk features; synthetic tests only until a separate market budget exists",
        "strategy_family": "volatility_state", "source_result_sha256": receipt["raw_result_sha256"],
        "market_backtests_authorized": 0, "network_authorized": False,
        "implementation_required": True, "feature_entry": "marketlab.family_research.risk_state_features"},
        key="family-next:volatility-state:" + receipt["raw_result_sha256"], max_attempts=1)
    decision = {"source_status": receipt["status"], "completed_family": "mean_reversion",
        "next_family": "volatility_state", "next_task_id": next_task["id"],
        "basis": "Distinct risk allocation with daily-data feasibility, not another parameter trial or extension of the spent18-cell batch",
        "market_backtests_authorized": 0, "implementation_required": True, "background_execution_claimed": False}
    ResearchMemory(storage.memory_path).remember("experience", "family-next:" + receipt["raw_result_sha256"],
        {"source": {"task_id": receipt["task_id"]}, "claim": decision, "status": "next_offline_implementation_selected_not_executed"})
    store.save_evidence("family-next:" + receipt["raw_result_sha256"], decision)


def run_family_backtest(data_root=v4.DEFAULT_DATA, *, storage=None):
    storage = storage or StorageManager()
    storage.verify()
    store, registry = Store(storage.queue_path), StrategyRegistry(storage.queue_path)
    task, strategy, protocol = _protocol(storage, store, registry)
    permission = _permission(storage, task, data_root)
    if not permission.get("allowed"):
        return {"status": "BLOCKED_PERMISSION", "actual_new_backtests": 0, "task_id": task["id"], "reason": permission.get("reason")}
    if task["execution_state"] == "COMPLETED_VERIFIED":
        receipt = task["result"]
        _artifact(receipt["raw_result_path"], receipt["raw_result_sha256"])
        _persist(storage, receipt)
        return {**receipt, "reused": True, "actual_new_backtests": 0}
    if task["attempts"] or _counts(store, task["id"])["reserved"]:
        return {"status": "BLOCKED_RECONCILIATION", "actual_new_backtests": 0, "task_id": task["id"],
                "counts": _counts(store, task["id"]), "reason": "No replay of interrupted or uncertain market work"}
    from .mean_reversion_adapter import verify_scenarios
    synthetic = verify_scenarios()
    if synthetic.get("passed") is not True or synthetic.get("synthetic_only") is not True or synthetic.get("market_backtest_count") != 0:
        raise ValueError("actual synthetic scenario verification required before market-data access")
    baseline = registry.get("c75dc29bd2a4730c")
    old_plan = _artifact(baseline["provenance"]["plan_path"], baseline["provenance"]["plan_sha256"])
    fingerprints = {name: sha(Path(__file__).with_name(name)) for name in
        ("family_backtest.py", "mean_reversion_adapter.py", "backtest.py", "nonbreakout_strategy.py",
         "trade_attribution.py", "optimization_evaluation.py", "corporate_actions.py", "strategy_registry.py",
         "research_permissions.py", "research_orchestrator.py", "execution_contract.py", "family_research.py")}
    configs = {str(p): sha(p) for p in (ROOT / "config/research_authorization.json", DEFAULT_CONSENT, ROOT / "config/optimization_policy.json")}
    prior_sources = {strategy["provenance"]["plan_path"]: PROTOCOL_SHA256,
        baseline["provenance"]["plan_path"]: baseline["provenance"]["plan_sha256"],
        baseline["provenance"]["result_path"]: baseline["provenance"]["raw_result_sha256"]}
    for old in store.list_tasks():
        if old["name"] in {"mechanism_development_pilot", "policy_optimization_hypothesis"} and old.get("result"):
            r = old["result"]
            prior_sources[r.get("raw_result_path") or r["raw_result"]] = r["raw_result_sha256"]
    runtime = {"strategy_id": STRATEGY_ID, "task_id": task["id"], "protocol_sha256": PROTOCOL_SHA256,
        "authorization_id": permission["authorization_id"], "max_backtests": 18, "max_attempts": 1,
        "scope": SCOPE, "folds": ["2019", "2020", "2021"], "scenarios": SCENARIOS,
        "spec": protocol["spec"], "evaluation_contract": protocol["family"]["evaluation_contract"],
        "gate_definition": {"max_worst_fold_drawdown": .10, "minimum_trades_per_fold": 1,
            "minimum_trades_per_symbol": 3, "minimum_mean_net_fold_return_exclusive": 0,
            "precedence": "risk_rejection_then_sample_inconclusive_then_efficacy"},
        "data_sha256": baseline["provenance"]["data_sha256"], "code_fingerprints": fingerprints,
        "config_fingerprints": configs, "prior_sources": prior_sources, "synthetic_verification": synthetic,
        "old_budget_reset": False, "prior_trials": 540, "independent_validation": False,
        "execution_details": "Cost stress10bp/side; delay shifts entry signal exactly1 supplied session only, all exits unchanged; no baseline rerun or performance selection"}
    directory = Path(task["payload"]["protocol_path"]).parent
    plan_path, result_path = directory / "execution_plan.json", directory / "raw_result.json"
    plan_hash = v4._immutable_json(plan_path, runtime)
    for filename, expected in fingerprints.items():
        raw = Path(__file__).with_name(filename).read_bytes()
        if sha(Path(__file__).with_name(filename)) != expected:
            raise ValueError("execution source changed before freezing")
        snapshot = directory / "execution_source" / filename
        snapshot.parent.mkdir(parents=True, exist_ok=True)
        if snapshot.exists():
            if snapshot.is_symlink() or snapshot.read_bytes() != raw:
                raise ValueError("immutable execution source changed")
        else:
            with snapshot.open("xb") as stream:
                stream.write(raw)
    worker, market_read = "mean-reversion18", False

    def authorized(_=None):
        fresh = _permission(storage, task, data_root)
        stable = all(sha(p) == h for p, h in {**configs, **prior_sources}.items())
        stable = stable and all(sha(Path(__file__).with_name(n)) == h for n, h in fingerprints.items())
        return {"allowed": fresh.get("allowed") is True and stable, "reason": fresh.get("reason", "source/policy changed")}

    def execute(*_):
        nonlocal market_read
        if not authorized()["allowed"]:
            raise OperationBlocked("permission_changed", "Permission or frozen source changed")
        manager = PermissionManager(consent_path=DEFAULT_CONSENT)
        bars, data_evidence = v4._load_development_data(Path(data_root), manager, old_plan)
        market_read = True
        running, cells = store.get(task["id"]), []
        for scenario in SCENARIOS:
            for symbol in SCOPE["symbols"]:
                for year in runtime["folds"]:
                    if not authorized()["allowed"] or _counts(store, task["id"])["reserved"] >= 18:
                        raise OperationBlocked("budget_or_permission_changed", "Fixed18-cell budget or permission boundary reached")
                    effect = f"{STRATEGY_ID}:{scenario['id']}:{symbol}:{year}"
                    cell = store.effect_once(task["id"], worker, running["token"], effect,
                        lambda: _cell(bars[symbol], scenario, symbol, year))
                    cells.append({"effect_key": effect, **cell})
        evaluation = evaluate_cells(cells)
        raw = {"plan_sha256": plan_hash, "protocol_sha256": PROTOCOL_SHA256, "strategy_id": STRATEGY_ID,
            "task_id": task["id"], "backtest_count": len(cells), "cells": cells, "evaluation": evaluation,
            "max_auto_status": "DEVELOPMENT_SUPPORT", "independent_validation": False,
            "data_evidence": data_evidence, "return_basis": "price_only"}
        raw_hash = v4._immutable_json(result_path, raw)
        return {"operation": "family_development_evaluation", "strategy_id": STRATEGY_ID, "task_id": task["id"],
            "protocol_sha256": PROTOCOL_SHA256, "authorization_id": permission["authorization_id"],
            "execution_plan_path": str(plan_path), "plan_sha256": plan_hash,
            "raw_result_path": str(result_path), "raw_result_sha256": raw_hash,
            "status": evaluation["status"], "evaluation": evaluation, "spec": protocol["spec"],
            "actual_new_backtests": len(cells), "backtest_count": len(cells), "ledger_complete": True,
            "optimization_performed": True, "market_data_read": True,
            "execution": {"performed": True, "operations": ["optimization"], "evidence_kind": "optimization"},
            "code_fingerprints": fingerprints, "data_sha256": runtime["data_sha256"], "permission": permission,
            "old_budget_reset": False, "cumulative_trials": 540 + len(cells), "independent_validation": False}

    if task["status"] == "blocked" and task["execution_state"] == "BLOCKED_PERMISSION":
        store.unblock(task["id"], retry_context=digest({"permission": permission, "plan_sha256": plan_hash}))
    store.run_one({KIND: execute}, task_ids={task["id"]}, worker=worker, lease_seconds=1900,
                  permission_callback=authorized, policy_context=digest(permission))
    final = store.get(task["id"])
    if final["execution_state"] != "COMPLETED_VERIFIED":
        counts = _counts(store, task["id"])
        failure = {"operation": "family_development_evaluation", "status": "FAILED_TECHNICAL",
            "task_id": task["id"], "actual_new_backtests": counts["done"], "reserved_cells": counts["reserved"],
            "uncertain_cells": counts["uncertain"], "cumulative_verified_trials": 540 + counts["done"],
            "market_data_read": market_read, "reason": final["error"], "no_automatic_retry": True}
        store.save_evidence("family-backtest:failure:" + digest(failure), failure)
        ResearchMemory(storage.memory_path).remember("experience", "family-backtest:failure:" + digest(failure),
            {"source": {"task_id": task["id"]}, "claim": failure, "status": "execution_failure_not_strategy_performance"})
        return failure
    _persist(storage, final["result"])
    if not all(sha(p) == h for p, h in {**configs, **prior_sources}.items()):
        raise ValueError("frozen evidence changed during development batch")
    return {**final["result"], "frozen_sources_unchanged": True, "reused": False}
