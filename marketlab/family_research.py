"""Bounded, offline family discovery on the existing queue; never grants a search budget."""
from __future__ import annotations

from collections import Counter
from contextlib import closing
from copy import deepcopy
from datetime import date, timedelta
import hashlib
import json
from math import sqrt
from pathlib import Path
from statistics import pstdev

from .execution_contract import OperationBlocked, digest
from .research_memory import ResearchMemory
from .research_orchestrator import Store
from .research_permissions import DEFAULT_CONSENT, PermissionManager
from .storage import StorageManager, connect_database
from .strategy_registry import StrategyRegistry
from . import strategy_optimization_v4 as v4

ROOT = Path(__file__).resolve().parents[1]
PREFIX = "family-research:"
SCOPE = {"symbols": ["sh.510300", "sh.510500"],
         "windows": [["2018-01-01", "2021-12-31"]]}


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _artifact(path, expected):
    path = Path(path)
    if path.is_symlink() or sha(path) != expected:
        raise ValueError("frozen research artifact changed")
    return json.loads(path.read_bytes())


def analyze_existing(registry, memory, store):
    """Reconcile old folds and new journals without pretending all old runs had journals."""
    baseline = registry.get("c75dc29bd2a4730c")
    if baseline is None:
        raise ValueError("registered historical baseline required")
    source = baseline["provenance"]
    plan = _artifact(source["plan_path"], source["plan_sha256"])
    result = _artifact(source["result_path"], source["raw_result_sha256"])
    entries = [r for r in registry.list() if r.get("raw_result") is not None
               and r["provenance"].get("plan_sha256") == source["plan_sha256"]]
    if (result["plan_sha256"] != source["plan_sha256"] or len(entries) != 72
            or result["backtest_count"] != 432
            or sum(len(c["folds"]) for c in result["candidates"]) != 432):
        raise ValueError("complete 432-fold frozen V4 evidence required")
    history = {r["task_id"]: r for r in memory.history()}
    for row in entries:
        record = history.get(row["provenance"]["memory_task_id"])
        if not record or record["result"] != row["raw_result"]:
            raise ValueError("historical Registry/Memory mismatch")
    actual, pilot_results, family_results = [], [], []
    policy_done = policy_reserved = pilot_done = family_done = 0
    for task in store.list_tasks():
        if task["name"] not in {"mechanism_development_pilot", "policy_optimization_hypothesis", "family_development_backtest"}:
            continue
        receipt = task.get("result")
        with closing(connect_database(store.path, mode="ro")) as db:
            effects = db.execute("SELECT state FROM execution_effects WHERE task_id=?", (task["id"],)).fetchall()
        done = sum(state == "done" for (state,) in effects)
        if task["name"] == "policy_optimization_hypothesis":
            policy_done += done
            policy_reserved += len(effects)
        elif task["name"] == "family_development_backtest":
            family_done += done
        else:
            pilot_done += done
        if not receipt or task["execution_state"] != "COMPLETED_VERIFIED":
            continue
        raw = _artifact(receipt.get("raw_result_path") or receipt["raw_result"], receipt["raw_result_sha256"])
        expected = 72 if task["name"] == "mechanism_development_pilot" else 18
        if len(effects) != expected or done != expected or raw["backtest_count"] != expected:
            raise ValueError("actual experiment journal/count mismatch")
        if task["name"] == "mechanism_development_pilot":
            for sid, evaluation in raw["evaluations"].items():
                strategy = registry.get(sid)
                pilot_results.append({"family": strategy["parameters"]["structure"],
                    "status": evaluation["status"], "reasons": evaluation["reasons"],
                    "primary_mean_fold_return": evaluation["scenarios"]["primary"]["mean_fold_return"],
                    "raw_result_sha256": receipt["raw_result_sha256"]})
        if task["name"] == "policy_optimization_hypothesis":
            actual.append({"task_id": task["id"], "name": task["payload"]["name"],
                           "status": receipt["status"], "reasons": receipt["evaluation"]["reasons"],
                           "baseline_noninferiority_passed": receipt["evaluation"]["baseline_noninferiority_passed"],
                           "raw_result_sha256": receipt["raw_result_sha256"]})
        if task["name"] == "family_development_backtest":
            family_results.append({"task_id": task["id"], "strategy_id": receipt["strategy_id"],
                "status": receipt["status"], "reasons": receipt["evaluation"]["reasons"],
                "raw_result_sha256": receipt["raw_result_sha256"]})
    failures = dict(Counter(reason for r in entries for reason in r.get("rejection_reasons", [])))
    empirical = {"frozen_v4_backtests": 432, "v4_candidates": 72,
                 "v4_eligible": len(result["eligible_candidate_ids"]),
                 "v4_failure_counts": failures, "mechanism_pilot_done": pilot_done,
                 "policy_done": policy_done, "policy_reserved": policy_reserved,
                 "verified_trial_count": 432 + pilot_done + policy_done + family_done,
                 "family_done": family_done, "family_results": family_results,
                 "policy_results": actual, "pilot_results": pilot_results,
                 "trial_interpretation": "Correlated development cells, not independent strategies or samples",
                 "causal_failure_assessment": {
                     "structure": "Sparse participation and failed stability gates are observed; causal attribution unproven.",
                     "environment": "Fold heterogeneity observed; no proven online regime explanation.",
                     "execution": "Anchored exit improves delay sensitivity but not baseline noninferiority; real fills unverified.",
                     "data": "Price-only rights/coverage do not certify dividends, untouched samples or executable liquidity."},
                 "old_evidence_basis": "432 saved folds with matching Registry/Memory; not per-cell journal",
                 "new_evidence_basis": "journal done states and hash-bound result artifacts"}
    exhausted_neighbors = len(entries) == 72 and not result["eligible_candidate_ids"]
    return {"empirical": empirical, "source": source,
            "breakout_decision": {"priority": "LOW" if exhausted_neighbors else "NORMAL",
                "reason": "Exhausted neighboring-rule search produced no eligible replacement; additional nearby parameters have low marginal value.",
                "not_proven": "Not proof that all trend strategies fail, or causal identification of structural/environmental/execution losses.",
                "reopen_when": "New independent mechanism or material data/execution evidence, separately finite authorized experiment."},
            "knowledge_gaps": ["Untouched independent sample", "Cash distributions/total returns",
                "Auction liquidity and partial fills", "Point-in-time market state and executable reference prices"]}


def family_catalog():
    """Separate hypotheses and contracts, not eight implemented or accepted strategies."""
    rows = [
        ("mean_reversion", "Temporary inventory/liquidity shocks may revert in a sideways state.",
         "Past20 close mean minus2 population SD, past60 near-flat mean; next open.",
         "Mean recovery, entry-relative3% close stop,5 sessions; next eligible open.",
         {"entry_cash_fraction": 0.30, "close_stop_fraction": 0.03, "max_holding_sessions": 5},
         "All scenarios positive mean net return; worst fold drawdown<=10%; >=3 trades per symbol and>=1 per fold, else inconclusive.",
         ["daily_ohlc"], "Mechanism fails if after-cost reversion is absent or losses cluster in persistent downtrends."),
        ("time_series_trend", "Gradual information diffusion may sustain direction without a price-level breakout.",
         "Past63-session signed return, entry on positive sign transition.",
         "Negative63-session return or volatility-scaled trailing close stop; no fixed20-session exit.",
         {"entry_cash_fraction": 0.50, "trailing_volatility_multiple": 3, "volatility_sessions": 20},
         "Net exposure-normalized trend capture and drawdown versus same-exposure passive control; minimum10 episodes per symbol.",
         ["daily_ohlc"], "Reject if costs/whipsaws erase continuation or return sign has no robust persistence."),
        ("volatility_state", "Volatility clustering may make backward-looking risk scaling useful; not a directional alpha claim.",
         "Past20 daily return SD; next-session target=min(.30,.10/annualized_vol).",
         "Reduce target as volatility rises; rebalance only when target changes by10pp.",
         {"entry_cash_fraction": 0.30, "target_annualized_volatility": 0.10, "rebalance_band": 0.10},
         "Realized risk reduction versus fixed same-cap exposure, after turnover costs; return alone cannot pass.",
         ["daily_ohlc"], "Reject if lag/gaps or turnover erase risk improvement; a volatility estimate is not a loss guarantee."),
        ("market_structure", "A failed downside auction followed by recovery may differ from upside breakout continuation.",
         "Prior swing low swept then reclaimed on a later close; freeze pivot without right-hand lookahead.",
         "Frozen swept-low failure or structural recovery; never same-bar fill.",
         {"entry_cash_fraction": 0.25, "max_failed_reclaim_sessions": 3},
         "Matched failed-auction cohorts, net expectancy, downside tails and adequate event count.",
         ["daily_ohlc"], "Reject indistinguishable/noisy swing detection or no net recovery effect."),
        ("multi_timescale", "Slow trend and fast pullback describe different information horizons.",
         "Completed-week slope plus daily pullback recovery; no unfinished-week aggregate.",
         "Slow-state reversal or fast recovery, separately frozen.",
         {"entry_cash_fraction": 0.40, "slow_completed_weeks": 13, "fast_sessions": 5},
         "Ablation versus each component with predeclared interaction and effective event count.",
         ["daily_ohlc", "verified_calendar"], "Reject if gains depend on incomplete weekly bars or one selected state."),
        ("adaptive_risk", "Risk-state transitions may justify asymmetric capital allocation rather than new entry alpha.",
         "Lagged drawdown/volatility state caps pre-existing signals; no hindsight state labels.",
         "Reduce exposure on risk state, restore only after causal hysteresis.",
         {"normal_cash_fraction": 0.40, "stress_cash_fraction": 0.10, "hysteresis_sessions": 5},
         "Tail loss and recovery opportunity cost versus constant-risk control; no Sharpe-only selection.",
         ["daily_ohlc"], "Reject if defensive state arrives late or permanently suppresses participation."),
        ("volume_price", "Unusual turnover may distinguish participation from unconfirmed price moves.",
         "Past20 relative volume with close location; daily volume is a participation proxy only.",
         "Participation decay or price invalidation, not book-liquidity assumptions.",
         {"entry_cash_fraction": 0.20, "relative_volume_sessions": 20},
         "Volume-unit consistency, incremental information over price-only control and cost sensitivity.",
         ["daily_ohlc", "volume", "verified_volume_units"], "Reject if unit changes or close-time availability explain the apparent signal."),
        ("execution_liquidity", "Execution timing/available liquidity may dominate a short-lived forecast.",
         "Signal age plus observed auction capacity, not final daily volume as open-time information.",
         "Cancel stale signals and cap participation using point-in-time available depth.",
         {"max_participation_fraction": 0.01, "max_signal_age_sessions": 1},
         "Realized fill probability, delay, impact and cancellation costs versus executable control.",
         ["daily_ohlc", "auction_depth", "timestamped_quotes"], "Reject without independent executable depth and order lifecycle evidence."),
    ]
    return [{"family": name, "epistemic_status": "hypothesis_not_market_evidence",
             "mechanism": mechanism, "signal": signal, "exit": exit_rule,
             "risk_contract": {"role": "A7", "long_only": True, "leverage": False,
                 "t_plus_one": True, "lot_size": 100, **risk,
                 "gap_risk": "Close rules and allocation caps cannot guarantee loss limits."},
             "evaluation_contract": {"role": "A8", "criterion": criterion,
                 "max_status": "DEVELOPMENT_SUPPORT", "independent_validation": False,
                 "scenarios": ["primary", "cost_stress", "entry_delay_stress"],
                 "selection_windows": ["2019", "2020", "2021"],
                 "multiplicity": "One frozen rule per separately authorized batch; all prior trials retained; no inferential alpha claim."},
             "required_data": required, "falsification": falsification,
             "implementation": "prototype" if name == "mean_reversion" else "hypothesis_only"}
            for name, mechanism, signal, exit_rule, risk, criterion, required, falsification in rows]


def rank_families(families, history):
    """Lower repeated failures, keeping mechanism failures distinct from missing data."""
    failures = Counter()
    for row in history:
        result = row.get("result", {})
        family = result.get("strategy_family") if isinstance(result, dict) else None
        if family and result.get("status") == "REJECTED":
            failures[family] += 1
    base = {"mean_reversion": 100, "volatility_state": 90, "time_series_trend": 80}
    ranked = []
    for family in families:
        missing = family.get("missing_data", [])
        penalty = 30 * failures[family["family"]]
        ranked.append({**family, "observed_failed_batches": failures[family["family"]],
                       "research_priority": base.get(family["family"], 50) - penalty - (100 if missing else 0),
                       "priority_basis": "mechanism diversity, repeated batch failures and current data feasibility; not ranked historical returns"})
    return sorted(ranked, key=lambda r: (-r["research_priority"], r["family"]))


def risk_state_features(bars):
    """Close-known volatility, for the NEXT supplied session only; no orders or returns."""
    from .backtest import _validate
    _validate(bars, None)
    result = []
    for i, bar in enumerate(bars):
        vol = None
        if i >= 20:
            vol = pstdev([bars[j]["close"] / bars[j - 1]["close"] - 1
                          for j in range(i - 19, i + 1)]) * sqrt(252)
        result.append({"known_at_close": bar["date"], "annualized_volatility": vol,
                       "next_session_target": None if vol is None else (min(0.30, 0.10 / vol) if vol else 0.30)})
    return result


def verify_risk_state():
    values = [100 * (1.02 if i % 2 else 0.98) for i in range(45)]
    bars = [{"date": (date(2018, 1, 1) + timedelta(days=i)).isoformat(),
             "open": x, "high": x + 1, "low": x - 1, "close": x, "volume": 10000}
            for i, x in enumerate(values)]
    prefix = risk_state_features(bars[:30])
    altered = deepcopy(bars)
    for bar in altered[30:]:
        for field in ("open", "high", "low", "close"):
            bar[field] *= 2
    assert risk_state_features(altered)[:30] == prefix
    assert all(0 < r["next_session_target"] <= .30 for r in prefix[20:])
    assert any(r["next_session_target"] < .30 for r in prefix[20:])
    return {"passed": True, "synthetic_only": True, "market_backtest_count": 0,
            "checks": ["future_prefix_invariance", "risk_scaling_nonempty", "next_session_only"],
            "status": "FEATURE_TESTED_NOT_STRATEGY_PERFORMANCE"}


def _contract(storage, kind, *, assertions=()):
    return {"original_goal": "Execute finite offline family research, not market performance search",
            "required_operations": [kind], "allowed_tools": ["handler:" + kind, "sqlite", "python_standard_library"],
            "paths": {"read": [str(ROOT), str(storage.root), str(v4.DEFAULT_DATA)], "write": [str(storage.root)]},
            "authorization": {"basis": "Explicit user request for offline implementation, existing-evidence learning and tests; no new market search grant"},
            "expected_outputs": [{"kind": "task_result"}],
            "assertions": [{"field": "market_backtest_count", "equals": 0}, *assertions],
            "resource_budget": {"max_operations": 1, "max_seconds": 180},
            "retry_safe": True,
            "completion_condition": "Actual operation receipt plus result assertions and durable task result",
            "stop_conditions": ["contract_error", "permission_denied", "numerical_error"]}


def _save(memory, key, kind, result, context, fingerprints):
    memory.save(key, kind, {"data_version": "existing-development-evidence-only",
        "source": context["source"], "hypothesis": "Explore mechanisms beyond the exhausted breakout lineage",
        "design": {"market_backtests_authorized": 0}, "parameters": {}, "result": result,
        "independent_evaluation": {"status": "not_performed"}, "failure_reason": [],
        "recommendations": ["Do not reuse exhausted budgets or revealed test data"],
        "code_fingerprints": fingerprints, "data_fingerprints": context["source"]["data_sha256"],
        "permission": {"basis": "user_requested_local_research_build_and_tests", "new_market_search": False}})


def run_family_research(*, data_root=v4.DEFAULT_DATA, max_tasks=4, storage=None):
    """A fresh process resumes finite persisted work; this does not deploy a scheduler."""
    if type(max_tasks) is not int or not 1 <= max_tasks <= 8:
        raise ValueError("max_tasks must be in1..8")
    storage = storage or StorageManager()
    storage.verify()
    registry, memory, store = StrategyRegistry(storage.queue_path), ResearchMemory(storage.memory_path), Store(storage.queue_path)
    # Completed batches must not starve their selected budget-free successor.
    if any(t["name"] == "volatility_state_prototype_build" for t in store.list_tasks()):
        from .risk_research import run_risk_research
        return run_risk_research(data_root=data_root, max_tasks=max_tasks, storage=storage)
    # A separately approved existing batch takes precedence over regenerating offline proposals.
    from .family_backtest import STRATEGY_ID, run_family_backtest
    if any(t["name"] == "family_development_backtest" and t["payload"].get("strategy_id") == STRATEGY_ID
           for t in store.list_tasks()):
        return run_family_backtest(data_root, storage=storage)
    context = analyze_existing(registry, memory, store)
    from .nonbreakout_strategy import SPEC, verify_prototype
    fingerprints = {name: sha(Path(__file__).with_name(name)) for name in
                    ("family_research.py", "nonbreakout_strategy.py", "backtest.py")}
    families = family_catalog()
    # Bind the executable rule, rather than a prose approximation, to its family contract.
    families[0]["executable_spec"] = SPEC
    priorities = {f["family"]: f["research_priority"] for f in rank_families(families, memory.history())}
    identity = digest({"context": context["empirical"], "sources": context["source"]["raw_result_sha256"],
                       "code": fingerprints, "priorities": priorities})
    kinds = ["family_knowledge_learning", "family_data_feasibility", "nonbreakout_prototype_test", "risk_state_causal_test"]
    tasks = []
    for index, kind in enumerate(kinds):
        parents = [tasks[0]["id"]] if index == 1 else [tasks[1]["id"]] if index == 2 else []
        tasks.append(store.create(kind, {"identity": identity}, key=PREFIX + identity + ":" + kind,
            depends_on=parents,
            priority=(1000 - index if index < 2 else priorities["mean_reversion" if index == 2 else "volatility_state"]),
            max_attempts=2,
            contract=_contract(storage, kind), retry_safe=True))

    def execute(kind, _payload, _checkpoint):
        if kind == "family_knowledge_learning":
            from .research_learning_agent import learn
            learned = learn(["docs/V2_LITERATURE_EVIDENCE.md", "docs/BAOSTOCK_ETF_DATA_AUDIT.md"])
            if learned["network_status"] != "not_requested":
                raise ValueError("offline learning must not make network requests")
            lessons = [
                {"topic": "price_action_market_structure", "class": "theory", "claim": "Causal pattern definitions must not use right-hand pivots or same-bar fills.", "application": "Freeze and test close-known signals before future observations."},
                {"topic": "trend_persistence_failure", "class": "empirical", "claim": context["breakout_decision"], "application": "Lower breakout-neighbor priority; do not infer all trend mechanisms fail."},
                {"topic": "volatility_clustering_regime", "class": "hypothesis", "claim": families[2]["mechanism"], "application": "Implement lagged risk features, not a claim of directional alpha."},
                {"topic": "liquidity_execution", "class": "unverified_experience", "claim": "Daily OHLCV cannot establish auction capacity, partial fills or actual slippage.", "application": "Block book-liquidity claims, retain cost/delay stress tests."},
                {"topic": "trend_momentum_mean_reversion", "class": "hypothesis", "claim": "Positive continuation and negative-deviation recovery are distinct hypotheses.", "application": "Implement mean recovery exits rather than inherit breakout10-low exit."},
                {"topic": "multiple_timescales", "class": "theory", "claim": "A completed-week state is unavailable before that week closes.", "application": "Require a verified calendar before weekly aggregation research."},
                {"topic": "capital_risk_budget", "class": "hypothesis", "claim": "30% entry allocation may reduce short-horizon reversal risk, but is not a daily exposure guarantee.", "application": "Separate reversion5-session/3% close stop from long-horizon trend risk."},
                {"topic": "market_strategy_failure", "class": "theory", "claim": "Repeated rule selection on revealed development data needs multiplicity accounting; gate failure is not causal attribution.", "application": "Retain540 trials; no rebranding revealed samples as independent evidence."},
            ]
            result = {"knowledge": lessons, "sources": learned, "analysis": context["empirical"],
                      "breakout_decision": context["breakout_decision"]}
            for lesson in lessons:
                memory.remember("theory" if lesson["class"] == "theory" else "experience",
                    PREFIX + digest({"lesson": lesson, "source": learned}),
                    {"source": learned["evidence"], "claim": lesson,
                     "status": lesson["class"] + "_not_independent_market_edge"})
        elif kind == "family_data_feasibility":
            manager = PermissionManager(consent_path=DEFAULT_CONSENT)
            decision = manager.check({"name": "local_data_quality_review", "payload": SCOPE})
            if not decision.get("allowed"):
                raise OperationBlocked("data_permission_required", "Existing local data grant is not effective", state="BLOCKED_PERMISSION")
            plan = _artifact(context["source"]["plan_path"], context["source"]["plan_sha256"])
            bars, evidence = v4._load_development_data(Path(data_root), manager, plan)
            coverage = {symbol: {**evidence[symbol], "year_rows": dict(Counter(b["date"][:4] for b in rows)),
                        "available_fields": ["open", "high", "low", "close", "volume"],
                        "warmup_only": "2018", "selection_years": ["2019", "2020", "2021"]}
                        for symbol, rows in bars.items()}
            available = {"daily_ohlc", "volume"}
            ranked = rank_families([{**family,
                "missing_data": sorted(set(family["required_data"]) - available),
                "data_feasible": set(family["required_data"]) <= available,
                "market_backtest_authorized": False} for family in families], memory.history())
            result = {"coverage": coverage, "permission": decision, "families": ranked,
                "data_limits": context["knowledge_gaps"], "market_data_read": True,
                "quality": "Price-only development; daily volume not available open liquidity; no untouched window."}
        elif kind == "nonbreakout_prototype_test":
            result = verify_prototype()
            if result.get("passed") is not True or result.get("synthetic_only") is not True or result.get("market_backtest_count") != 0:
                raise ValueError("actual synthetic prototype receipt required")
            protocol = {"family": families[0], "spec": SPEC, "code_fingerprints": fingerprints,
                "development_only": True, "market_backtests_authorized": 0,
                "requested_new_budget": {"hypotheses": 1, "cells": 18, "grid": False, "retry": False,
                    "scope": SCOPE, "warmup_only": "2018", "folds": ["2019", "2020", "2021"],
                    "scenarios": ["primary", "cost_stress", "entry_delay_stress"],
                    "no_other_windows": True, "max_seconds": 1800},
                "required_trade_ledger": ["signal_time", "fill_time", "exit_reason", "cost", "MFE", "MAE"],
                "historical_context_sha256": context["source"]["raw_result_sha256"]}
            path = storage.root / "history/artifacts/family_research" / digest(protocol) / "protocol.json"
            protocol_hash = v4._immutable_json(path, protocol)
            for filename, expected in fingerprints.items():
                raw = Path(__file__).with_name(filename).read_bytes()
                if hashlib.sha256(raw).hexdigest() != expected:
                    raise ValueError("prototype source changed during execution")
                snapshot = path.parent / "source" / filename
                snapshot.parent.mkdir(parents=True, exist_ok=True)
                if snapshot.exists():
                    if snapshot.is_symlink() or snapshot.read_bytes() != raw:
                        raise ValueError("immutable source snapshot mismatch")
                else:
                    with snapshot.open("xb") as stream:
                        stream.write(raw)
            strategy_id = "mean-reversion:" + protocol_hash[:20]
            registry.register({"strategy_id": strategy_id, "parent_strategy_id": None,
                "hypothesis": families[0]["mechanism"], "parameters": SPEC,
                "risk_contract": families[0]["risk_contract"], "evaluation_contract": families[0]["evaluation_contract"],
                "provenance": {"plan_path": str(path), "plan_sha256": protocol_hash,
                    "raw_result_sha256": context["source"]["raw_result_sha256"],
                    "result_path": context["source"]["result_path"],
                    "evidence_role": "historical_context_only_not_candidate_performance",
                    "code_fingerprints": fingerprints, "data_sha256": context["source"]["data_sha256"]}})
            result = {**result, "strategy_id": strategy_id, "protocol_path": str(path),
                      "protocol_sha256": protocol_hash, "status": "PROTOTYPE_TESTED_MARKET_UNTESTED"}
        elif kind == "risk_state_causal_test":
            result = verify_risk_state()
        else:
            raise ValueError("unknown offline family task")
        result = {**result, "market_backtest_count": 0, "independent_validation": False,
                  "execution": {"operations": [kind], "evidence_kind": "offline_research_not_market_performance"}}
        _save(memory, PREFIX + identity + ":" + kind, kind, result, context, fingerprints)
        return result

    # Only these newly scoped handlers are claimable; unrelated legacy tasks are never replayed.
    outcomes = store.run_pending({kind: execute for kind in kinds}, max_tasks=max_tasks,
        permission_callback=lambda task: {"allowed": task["name"] in kinds},
        worker="offline-family-director", task_ids=[t["id"] for t in tasks])
    prototype = store.get(tasks[2]["id"])
    pending_backtest = None
    if prototype["execution_state"] == "COMPLETED_VERIFIED":
        payload = {"strategy_id": prototype["result"]["strategy_id"],
                   "protocol_path": prototype["result"]["protocol_path"],
                   "protocol_sha256": prototype["result"]["protocol_sha256"], "requested_cells": 18}
        contract = {**_contract(storage, "family_development_backtest"),
            "original_goal": "Pending separately approved18-cell mean-reversion development experiment",
            "required_operations": ["optimization"],
            "authorization": {"basis": "NOT_GRANTED; this task is a finite budget request, not executable permission"},
            "expected_outputs": [{"kind": "file", "path": str(Path(payload["protocol_path"]).with_name("raw_result.json"))}],
            "assertions": [{"field": "backtest_count", "equals": 18}, {"field": "ledger_complete", "equals": True}],
            "resource_budget": {"max_operations": 18, "max_seconds": 1800}, "retry_safe": False,
            "completion_condition": "Actual authorized18 cells, complete ledgers and Registry/Memory evaluation, at most DEVELOPMENT_SUPPORT"}
        pending_backtest = store.create("family_development_backtest", payload,
            key=PREFIX + digest(payload) + ":market-budget", max_attempts=1, contract=contract)
        if pending_backtest["status"] == "ready":
            store.block_operation(pending_backtest["id"], OperationBlocked(
                "new_family_budget_not_granted", "Existing bound hypotheses spent36/36; mean-reversion has no separately approved cells",
                state="BLOCKED_PERMISSION", target={"strategy_id": payload["strategy_id"], "operation": "new_family_backtest"},
                context=digest(payload), retry_when="User approves a separate finite18-cell batch bound to this protocol; adapter must enforce grant before any market evaluation"))
        pending_backtest = store.get(pending_backtest["id"])
    owned = [store.get(t["id"]) for t in tasks]
    next_task = next((t for t in owned if t["status"] == "ready" and
                     all(store.get(p)["execution_state"] == "COMPLETED_VERIFIED" for p in t["depends_on"])), None)
    summary = {"operation": "offline_multi_family_research", "new_market_backtests": 0,
        "historical_trials": context["empirical"]["verified_trial_count"],
        "breakout_priority": context["breakout_decision"]["priority"],
        "directions": [{"family": f["family"], "mechanism": f["mechanism"], "implementation": f["implementation"]} for f in families],
        "tasks": [{"id": t["id"], "name": t["name"], "state": t["execution_state"]} for t in owned],
        "executed_now": len(outcomes), "next_executable_task": None if next_task is None else {"id": next_task["id"], "name": next_task["name"]},
        "prototype": prototype["result"],
        "pending_backtest": None if pending_backtest is None else {"id": pending_backtest["id"], "state": pending_backtest["execution_state"], "requested_cells": 18},
        "next_action": "execute_queued_offline_task" if next_task else "separate_finite_budget_required_for_market_backtest; no_more_distinct_queued_offline_work",
        "scheduler_deployed": False, "independent_validation": False}
    store.save_evidence(PREFIX + identity + ":summary:" + digest(summary), summary)
    memory.remember("experience", PREFIX + digest(summary), {"source": {"task_ids": [t["id"] for t in owned]},
        "claim": summary, "status": "offline_research_and_prototype_only"})
    return summary
