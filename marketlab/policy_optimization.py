"""Policy-bound, once-only registered cells. No grid, retries or implicit authorization."""
from __future__ import annotations

from contextlib import closing
import hashlib
import json
from pathlib import Path

from .backtest import DEFAULT_CONFIG
from .research_memory import ResearchMemory
from .research_orchestrator import Store
from .research_permissions import DEFAULT_CONSENT, PermissionManager
from .storage import StorageManager, connect_database
from .strategy_registry import StrategyRegistry
from . import strategy_optimization_v4 as v4

ROOT = Path(__file__).resolve().parents[1]
POLICY = ROOT / "config/optimization_policy.json"
AUTHORIZATION = ROOT / "config/research_authorization.json"
PREREGISTRATION = "history/artifacts/trade_diagnostics/0d26fde836ed85062ee1/hypotheses.json"
PREREGISTRATION_SHA256 = "8a07c26bbda778af87b27554134aaa91fe334434238a1041db74e8e341969dbe"
BASELINE = "c75dc29bd2a4730c"


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _key(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, allow_nan=False).encode()).hexdigest()


def _read(path, expected=None):
    path = Path(path)
    if path.is_symlink():
        raise ValueError("symlinked policy/evidence is not accepted")
    raw = path.read_bytes()
    if expected is not None and hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError("frozen artifact fingerprint mismatch")
    return json.loads(raw)


def _configuration(storage):
    from .optimization_policy import validate_policy, check_gates
    policy = _read(POLICY)
    hypotheses = _read(storage.root / PREREGISTRATION, PREREGISTRATION_SHA256)
    ordered = validate_policy(policy, hypotheses)
    authorization, consent = _read(AUTHORIZATION), _read(DEFAULT_CONSENT)
    return policy, hypotheses, ordered, check_gates(policy, authorization, consent)


def _fingerprints():
    return {name: _sha(Path(__file__).with_name(name)) for name in
            ("policy_optimization.py", "optimization_policy.py", "optimization_evaluation.py",
             "optimization_adapters.py", "backtest.py", "research_mechanisms.py", "trade_attribution.py")}


def _persist(storage, strategies, receipt, *, key):
    registry = StrategyRegistry(storage.queue_path)
    for strategy in strategies:
        registry.record_policy_optimization(strategy["strategy_id"], receipt)
    ResearchMemory(storage.memory_path).save(key, "policy_optimization", {
        "data_version": "preregistered-development-only2018-2021", "source": receipt["preregistration_path"],
        "hypothesis": [s["hypothesis"] for s in strategies], "design": receipt.get("execution_plan", {}),
        "parameters": [s["parameters"] for s in strategies], "result": receipt,
        "independent_evaluation": {"status": "not_performed"}, "failure_reason": receipt.get("blockers", []),
        "recommendations": ["No grid/retry/retune; no promotion beyond DEVELOPMENT_SUPPORT"],
        "code_fingerprints": receipt["code_fingerprints"], "data_fingerprints": receipt["data_sha256"],
        "permission": receipt["gates"]})
    Store(storage.queue_path).save_evidence(key, receipt)
    return receipt


def _cell(rows, strategy, scenario, year, control, performance_use_permitted):
    from .optimization_adapters import run_adapter
    from .trade_attribution import diagnose_pair
    start, end = year + "-01-01", year + "-12-31"
    bars = [bar for bar in rows if bar["date"] <= end]
    run = run_adapter(bars, strategy["parameters"]["structure"], scenario, start)
    equity = [point["equity"] for point in run["equity"] if start <= point["date"] <= end]
    if len(equity) < 3 or run["metrics"]["open_quantity"] != 0:
        raise ValueError("missing fold equity or incomplete open-position ledger")
    trades = run["trades"]
    metrics = {"symbol": control["symbol"], "fold": year, "validation_window": [start, end],
        "price_return": equity[-1] / DEFAULT_CONFIG["initial_cash"] - 1,
        "max_drawdown": run["metrics"]["max_drawdown"], "sharpe": v4._sharpe(equity),
        "round_trips": len(trades), "total_cost": run["metrics"]["total_cost"],
        "total_commission": run["metrics"]["total_commission"], "total_slippage": run["metrics"]["total_slippage"],
        "gross_turnover": sum(t["quantity"] * (t["entry_reference_price"] + t["exit_reference_price"]) for t in trades) / 100000,
        "benchmark_price_return": run["metrics"]["benchmark"]["price_return"], "return_basis": "price_only",
        "equity_observations": len(equity)}
    cell = {"strategy_id": strategy["strategy_id"], "mechanism": strategy["parameters"]["structure"],
        "symbol": control["symbol"], "fold": year, "scenario": scenario["id"], "metrics": metrics, "trades": trades,
        "execution": {"performed": True, "engine": "marketlab.backtest.run_backtest"},
        "performance_use_permitted": performance_use_permitted,
        "performance_basis": "operator consent assertion; not independent source/total-return/tradeability certification" if performance_use_permitted else "local_historical_research_only_not_authorized_performance"}
    cell["trade_ledger"] = diagnose_pair(bars, control, cell)["trades"]["candidate"]
    adapter = run["adapter"]
    dates = {bar["date"]: i for i, bar in enumerate(bars)}
    delay = scenario["extra_entry_delay_sessions"]
    cell["signal_ledger"] = [{"original_signal_date": day,
        "scheduled_signal_date": bars[dates[day] + delay]["date"] if dates[day] + delay < len(bars) else None}
        for day in adapter["original_entry_signals"]]
    if {row["scheduled_signal_date"] for row in cell["signal_ledger"] if row["scheduled_signal_date"] is not None} != set(adapter["scheduled_entry_signals"]):
        raise ValueError("original and scheduled signal vectors disagree")
    originals = set(adapter["original_entry_signals"])
    if (len(cell["trade_ledger"]) != len(trades)
            or any(t["original_entry_signal_date"] not in originals for t in cell["trade_ledger"])):
        raise ValueError("unreconciled trade/signal ledger")
    cell["ledger_complete"] = True
    return cell


def _continuation(rows, candidate, control):
    from .trade_mechanism_research import reconstruct_ledger
    ledger = reconstruct_ledger(rows, candidate)["daily"]
    total, cohorts = 0.0, []
    for trade in control["trades"]:
        if trade["reason"] != "max_holding_days":
            continue
        first = trade["exit_date"]
        if not any(t["entry_date"] < first and (first < t["exit_date"] or
                   (first == t["exit_date"] and t["forced_liquidation"])) for t in candidate["trades"]):
            continue
        next_entry = next((t["entry_date"] for t in control["trades"] if t["entry_date"] > first), None)
        until = next_entry or candidate["metrics"]["validation_window"][1]
        # Fixed actual positions only; disjoint baseline-flat extensions avoid double attribution.
        intraday = [point for point in ledger if first <= point["date"] and
                    (point["date"] < until or (next_entry is None and point["date"] == until))]
        pnl = sum(point["intraday_pnl"] - point["modeled_cost"] for point in intraday)
        pnl += sum(point["overnight_pnl"] for point in ledger if first < point["date"] <= until)
        if next_entry is not None:
            pnl -= sum(t["exit_commission"] + t["exit_slippage"] for t in candidate["trades"]
                       if t["exit_date"] == until and not t["forced_liquidation"])
        total += pnl
        cohorts.append({"baseline_time_exit": first, "next_baseline_entry_or_fold_end": until, "marked_net_continuation": pnl})
    return total, cohorts


def optimize(data_root=v4.DEFAULT_DATA):
    from .optimization_adapters import verify_adapters
    from .optimization_evaluation import evaluate_hypothesis

    storage = StorageManager()
    policy, hypotheses, ordered, gates = _configuration(storage)
    registry, store = StrategyRegistry(storage.queue_path), Store(storage.queue_path)
    registered = [s for s in registry.list() if s["provenance"].get("plan_sha256") == PREREGISTRATION_SHA256]
    by_name = {s["parameters"]["structure"]: s for s in registered}
    if len(registered) != 2 or set(by_name) != {h["name"] for h in ordered}:
        raise ValueError("exact two preregistered Registry candidates required")
    for hypothesis in ordered:
        strategy = by_name[hypothesis["name"]]
        if (strategy["hypothesis"] != hypothesis or strategy["risk_contract"] != hypothesis["risk_contract"]
                or strategy["evaluation_contract"] != hypothesis["evaluation_contract"]):
            raise ValueError("Registry candidate differs from immutable preregistration")
    fingerprints = _fingerprints()
    base = {"operation": "policy_optimization", "preregistration_path": str(storage.root / PREREGISTRATION),
        "preregistration_sha256": PREREGISTRATION_SHA256, "source_raw_result_sha256": hypotheses["source_raw_result_sha256"],
        "policy_sha256": _sha(POLICY), "confirmed_by_user": policy["confirmed_by_user"], "confirmed_at": policy["confirmed_at"],
        "authorization_sha256": _sha(AUTHORIZATION), "consent_sha256": _sha(DEFAULT_CONSENT),
        "code_fingerprints": fingerprints, "data_sha256": hypotheses["data_sha256"], "gates": gates,
        "performance_use_permitted": gates["performance_use_permitted"], "independent_validation": False,
        "prior_frozen_trials": 504, "old_budget_reset": False, "new_hypotheses_proposed": 0}
    if not gates["allowed"]:
        receipt = {**base, "status": "BLOCKED_PERMISSION", "blockers": gates["blockers"],
            "strategy_ids": [by_name[h["name"]]["strategy_id"] for h in ordered],
            "actual_new_backtests": 0, "market_data_read": False,
            "execution": {"performed": False, "blocked_before_market_data": True},
            "cumulative_trials": 504 + _completed(store),
            "cumulative_trial_reservation_ceiling": 504 + _spent(store)}
        return _persist(storage, [by_name[h["name"]] for h in ordered], receipt, key="policy-optimization:blocker:" + _key(receipt))
    synthetic = verify_adapters()
    if synthetic.get("passed") is not True or synthetic.get("market_backtest_count") != 0:
        raise ValueError("actual adapter synthetic verification required")
    source_diagnostic = _read(hypotheses["source_diagnostic_path"], hypotheses["source_diagnostic_sha256"])
    source = _read(source_diagnostic["source_raw_result_path"], hypotheses["source_raw_result_sha256"])
    if source["backtest_count"] != 72 or source["successful_backtests"] != 72:
        raise ValueError("complete frozen controls required")
    baseline = registry.get(BASELINE)
    old_plan = _read(baseline["provenance"]["plan_path"], baseline["provenance"]["plan_sha256"])
    source_immutables = {path: _sha(path) for path in (str(storage.root / PREREGISTRATION), source_diagnostic["source_raw_result_path"],
        baseline["provenance"]["plan_path"], baseline["provenance"]["result_path"])}
    configuration_hashes = {str(path): _sha(path) for path in (POLICY, AUTHORIZATION, DEFAULT_CONSENT)}
    results, bars = [], None
    for hypothesis in ordered:
        strategy = by_name[hypothesis["name"]]
        task_key = "policy-optimization:" + _key({"name": hypothesis["name"], "source": hypothesis["source_raw_result_sha256"]})
        previous = next((t for t in store.list_tasks() if t["idempotency_key"] == task_key), None)
        if previous:
            if previous["execution_state"] == "COMPLETED_VERIFIED":
                _read(previous["result"]["raw_result_path"], previous["result"]["raw_result_sha256"])
                _persist(storage, [strategy], previous["result"], key="policy-optimization:result:" + previous["result"]["execution_plan_sha256"])
                results.append({**previous["result"], "reused": True})
                continue
            return {**base, "status": "BLOCKED_RECONCILIATION", "actual_new_backtests": sum(r["actual_new_backtests"] for r in results if not r.get("reused")),
                "blockers": ["已有任务未完成或效果不确定；无自动重试，需核对原任务回执。"], "task_id": previous["id"], "results": results}
        if _spent(store) >= 36:
            raise ValueError("bound two-hypothesis budget exhausted; cannot reset through code/policy changes")
        controls_name = "breakout_only" if hypothesis["name"] == "structure_failure_exit" else "momentum_hysteresis"
        controls = [c for c in source["cells"] if c["mechanism"] == controls_name]
        baseline_controls = [c for c in source["cells"] if c["mechanism"] == "breakout_only"]
        runtime = {**base, "strategy_id": strategy["strategy_id"], "hypothesis": hypothesis,
            "control_effect_keys": [c["effect_key"] for c in controls], "max_backtests": 18, "max_attempts": 1,
            "control_reuse": "saved frozen controls only; no control reruns", "synthetic_verification": synthetic,
            "continuation_measure": "Actual fixed-fill marked PnL in disjoint baseline-flat extensions after max-holding exits, ending at next baseline entry/fold end; costs within extension; descriptive, not unique causal attribution."}
        directory = storage.root / "history/artifacts/policy_optimization" / task_key.split(":")[-1][:20] / _key(runtime)[:20]
        plan_path, result_path = directory / "plan.json", directory / "raw_result.json"
        plan_hash = v4._immutable_json(plan_path, runtime)
        contract = {"original_goal": "Execute exactly18 registered cells of one policy-bound hypothesis, with full trade ledger and frozen gates",
            "required_operations": ["optimization"], "allowed_tools": ["handler:policy_optimization_hypothesis", "sqlite", "python_standard_library"],
            "paths": {"read": [str(ROOT), str(storage.root), str(Path(data_root).resolve())], "write": [str(storage.root)]},
            "authorization": {"basis": "user-confirmed optimization_policy plus global authorization and scoped data consent", "policy_sha256": base["policy_sha256"]},
            "expected_outputs": [{"kind": "file", "path": str(result_path)}],
            "assertions": [{"field": "actual_new_backtests", "equals": 18}, {"field": "ledger_complete", "equals": True}],
            "resource_budget": {"max_operations": 18, "max_seconds": 1800}, "retry_safe": False,
            "completion_condition": "18 journaled cells, saved trade ledgers, frozen gate verdict and Registry/Memory receipts, at most DEVELOPMENT_SUPPORT",
            "stop_conditions": ["permission_changed", "numerical_data_contract_or_lookahead_error", "no_trade_ledger", "18_cell_cap"]}
        task = store.create("policy_optimization_hypothesis", {"name": hypothesis["name"], "source_raw_result_sha256": hypothesis["source_raw_result_sha256"], "plan_sha256": plan_hash}, key=task_key, max_attempts=1, contract=contract)
        worker = "policy-optimizer"

        def authorized(_=None):
            fresh = _configuration(storage)[3]
            stable = all(_sha(path) == digest for path, digest in configuration_hashes.items())
            return {"allowed": fresh["allowed"] and stable, "reason": "policy/authorization/consent changed" if not stable else "; ".join(fresh["blockers"])}

        def execute(*_):
            nonlocal bars
            if not authorized()["allowed"] or _spent(store) >= 36:
                raise ValueError("current policy/permission or total budget does not permit execution")
            if bars is None:
                bars, _evidence = v4._load_development_data(Path(data_root), PermissionManager(v4.DEFAULT_GRANT, DEFAULT_CONSENT), old_plan)
            cells, evidence = [], {"post_time_exit_net_continuation": {}, "cohorts": {}}
            running = store.get(task["id"])
            for scenario in hypothesis["evaluation_contract"]["scenarios"]:
                net, cohorts = 0.0, []
                for symbol in ("sh.510300", "sh.510500"):
                    for year in ("2019", "2020", "2021"):
                        if not authorized()["allowed"] or _spent(store) >= 36 or len(cells) >= 18:
                            raise ValueError("permission changed or fixed registered budget exhausted")
                        control = next(c for c in controls if (c["scenario"], c["symbol"], c["fold"]) == (scenario["id"], symbol, year))
                        effect = f"{strategy['strategy_id']}:{scenario['id']}:{symbol}:{year}"
                        measured = store.effect_once(task["id"], worker, running["token"], effect,
                            lambda: _cell(bars[symbol], strategy, scenario, year, control, gates["performance_use_permitted"]))
                        cell = {"effect_key": effect, **measured}
                        cells.append(cell)
                        if hypothesis["name"] == "structure_failure_exit":
                            pnl, examples = _continuation(bars[symbol], cell, control)
                            net += pnl
                            cohorts.extend({"symbol": symbol, "fold": year, **item} for item in examples)
                evidence["post_time_exit_net_continuation"][scenario["id"]] = net
                evidence["cohorts"][scenario["id"]] = cohorts
            verdict = evaluate_hypothesis(hypothesis, cells, controls, baseline_controls, evidence)
            raw = {"plan_sha256": plan_hash, "backtest_count": len(cells), "strategy_id": strategy["strategy_id"], "cells": cells,
                "evaluation": verdict, "mechanism_evidence": evidence, "max_auto_status": "DEVELOPMENT_SUPPORT",
                "performance_use_permitted": gates["performance_use_permitted"], "independent_validation": False}
            raw_hash = v4._immutable_json(result_path, raw)
            receipt = {**base, "status": verdict["status"], "strategy_ids": [strategy["strategy_id"]],
                "actual_new_backtests": len(cells), "backtest_count": len(cells), "optimization_performed": True,
                "plan_sha256": plan_hash, "market_data_read": True, "ledger_complete": all(c["ledger_complete"] for c in cells),
                "execution": {"performed": True, "operations": ["optimization"], "evidence_kind": "optimization"},
                "execution_plan_path": str(plan_path), "execution_plan_sha256": plan_hash, "execution_plan": runtime,
                "raw_result_path": str(result_path), "raw_result_sha256": raw_hash, "evaluation": verdict, "task_id": task["id"],
                "cumulative_trials": 504 + _spent(store)}
            return receipt

        store.run_one({"policy_optimization_hypothesis": execute}, task_ids={task["id"]}, worker=worker,
                      lease_seconds=1900, permission_callback=authorized, policy_context=_key(configuration_hashes))
        final = store.get(task["id"])
        if final["execution_state"] != "COMPLETED_VERIFIED":
            receipt = {**base, "status": "FAILED_TECHNICAL", "strategy_ids": [strategy["strategy_id"]],
                "task_id": task["id"], "actual_new_backtests": _task_done(store, task["id"]),
                "reserved_cells": _task_spent(store, task["id"]),
                "uncertain_cells": _task_spent(store, task["id"]) - _task_done(store, task["id"]),
                "execution": {"performed": False, "failed_task": True}, "market_data_read": bars is not None,
                "blockers": [str(final["error"])], "cumulative_trials": 504 + _completed(store),
                "cumulative_trial_reservation_ceiling": 504 + _spent(store)}
            return _persist(storage, [strategy], receipt, key="policy-optimization:failure:" + _key(receipt))
        _persist(storage, [strategy], final["result"], key="policy-optimization:result:" + final["result"]["execution_plan_sha256"])
        results.append(final["result"])
        if final["result"]["status"] == "INVALID":
            break
    assert all(_sha(path) == digest for path, digest in source_immutables.items())
    summary = {**base, "status": "CYCLE_COMPLETE" if len(results) == 2 else "STOPPED_INVALID_RESULT", "results": results,
        "actual_new_backtests": sum(r["actual_new_backtests"] for r in results if not r.get("reused")),
        "cumulative_trials": 504 + _spent(store), "cycle_hypothesis_cap": 2, "cycle_cell_cap": 36,
        "max_auto_status": "DEVELOPMENT_SUPPORT", "frozen_artifacts_unchanged": True}
    store.save_evidence("policy-optimization:cycle:" + _key(summary), summary)
    return summary


def _task_spent(store, task_id):
    with closing(connect_database(store.path, mode="ro")) as db:
        return db.execute("SELECT count(*) FROM execution_effects WHERE task_id=?", (task_id,)).fetchone()[0]


def _spent(store):
    return sum(_task_spent(store, task["id"]) for task in store.list_tasks() if task["name"] == "policy_optimization_hypothesis")


def _task_done(store, task_id):
    with closing(connect_database(store.path, mode="ro")) as db:
        return db.execute("SELECT count(*) FROM execution_effects WHERE task_id=? AND state='done'", (task_id,)).fetchone()[0]


def _completed(store):
    return sum(_task_done(store, task["id"]) for task in store.list_tasks() if task["name"] == "policy_optimization_hypothesis")
