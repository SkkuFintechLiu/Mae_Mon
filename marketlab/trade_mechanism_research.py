"""Deterministic diagnostics of frozen executions, never strategy replay or parameter search."""
from __future__ import annotations

from collections import Counter, defaultdict
from contextlib import closing
import hashlib
import json
from pathlib import Path

from .backtest import DEFAULT_CONFIG, _entry_filters_pass
from .research_director_v2 import ResearchDirectorV2
from .research_memory import ResearchMemory
from .research_orchestrator import Store
from .research_permissions import DEFAULT_CONSENT, PermissionManager
from .storage import StorageManager, connect_database
from .strategy_registry import StrategyRegistry
from . import strategy_optimization_v4 as v4

BASELINE = "c75dc29bd2a4730c"


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _identity(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, allow_nan=False).encode()).hexdigest()


def _artifact(path, digest):
    path = Path(path)
    if path.is_symlink() or _sha(path) != digest:
        raise ValueError("frozen evidence missing or hash mismatch: " + str(path))
    return json.loads(path.read_bytes())


def _execution_snapshot(storage):
    # Only existing backtest journals and budgets, not a repeat infrastructure acceptance.
    with closing(connect_database(storage.queue_path, mode="ro")) as db:
        effects = list(db.execute("SELECT task_id,effect_key,state,result FROM execution_effects ORDER BY task_id,effect_key"))
        grants = list(db.execute("SELECT authorization_id,document,revoked_reason FROM authorization_ledger ORDER BY authorization_id"))
    return {"execution_effects_sha256": _identity(effects), "execution_effect_count": len(effects),
            "authorization_sha256": _identity(grants)}


def _trend_screen(bars_by_symbol, cells, strategies):
    """Apply frozen filters to observed baseline signals, not to hypothetical trade paths."""
    output = []
    for strategy in strategies:
        p = strategy["parameters"]
        if not (p.get("structure") == "trend_confirmed" and p.get("entry_lookback") == 20
                and p.get("exit_lookback") == 10 and p.get("max_holding_days") == 20):
            continue
        filters = {key: p[key] for key in ("trend_lookback", "volatility_lookback", "max_annualized_volatility")}
        observations = []
        for cell in cells:
            if cell["strategy_id"] != BASELINE or cell["scenario"] != "primary":
                continue
            bars = bars_by_symbol[cell["symbol"]]
            ix = {bar["date"]: i for i, bar in enumerate(bars)}
            for index, trade in enumerate(cell["trades"]):
                i = ix[trade["entry_signal_date"]]
                observations.append({"symbol": cell["symbol"], "fold": cell["fold"], "baseline_trade_index": index,
                    "signal_date": trade["entry_signal_date"], "filter_pass": _entry_filters_pass(bars, i, filters),
                    "baseline_net_profit": trade["net_profit"], "baseline_profitable": trade["net_profit"] > 0})
        excluded = [row for row in observations if not row["filter_pass"]]
        output.append({"strategy_id": strategy["strategy_id"], "frozen_filters": filters,
            "observed_baseline_signals": observations, "excluded_count": len(excluded),
            "excluded_baseline_winners": sum(row["baseline_profitable"] for row in excluded),
            "excluded_baseline_losers": sum(row["baseline_net_profit"] < 0 for row in excluded),
            "excluded_baseline_net_profit": sum(row["baseline_net_profit"] for row in excluded),
            "candidate_actual_trades_available": False,
            "limitation": "V4 stores aggregate folds, not unique trades. This is baseline-signal screening, not reconstructed candidate PnL, avoided losses or a causal effect."})
    return output


def reconstruct_ledger(bars, cell):
    """Mark recorded quantities to prices; never generate orders or resize positions."""
    start, end = cell["metrics"]["validation_window"]
    rows = [bar for bar in bars if start <= bar["date"] <= end]
    entries, exits = {}, {}
    for trade in cell["trades"]:
        if trade["entry_date"] in entries or trade["exit_date"] in exits:
            raise ValueError("multiple fills per side/date cannot be uniquely reconstructed")
        entries[trade["entry_date"]], exits[trade["exit_date"]] = trade, trade
    cash, quantity, previous_equity, peak = 100000.0, 0, 100000.0, 100000.0
    ledger, drawdown = [], 0.0
    previous_close = rows[0]["open"]
    for bar in rows:
        day, opening, close = bar["date"], bar["open"], bar["close"]
        prior_quantity, cost = quantity, 0.0
        entry, exit_trade = entries.get(day), exits.get(day)
        if exit_trade and not exit_trade["forced_liquidation"]:
            assert quantity == exit_trade["quantity"]
            cash += quantity * exit_trade["exit_price"] - exit_trade["exit_commission"]
            cost += exit_trade["exit_commission"] + exit_trade["exit_slippage"]
            quantity = 0
        if entry:
            assert quantity == 0
            quantity = entry["quantity"]
            cash -= quantity * entry["entry_price"] + entry["entry_commission"]
            cost += entry["entry_commission"] + entry["entry_slippage"]
        intraday_quantity = quantity
        if exit_trade and exit_trade["forced_liquidation"]:
            assert quantity == exit_trade["quantity"]
            cash += quantity * exit_trade["exit_price"] - exit_trade["exit_commission"]
            cost += exit_trade["exit_commission"] + exit_trade["exit_slippage"]
            quantity = 0
        equity = cash + quantity * close
        overnight_pnl = prior_quantity * (opening - previous_close)
        intraday_pnl = intraday_quantity * (close - opening)
        assert abs(equity - previous_equity - overnight_pnl - intraday_pnl + cost) < 1e-6
        peak = max(peak, equity)
        drawdown = max(drawdown, 1 - equity / peak)
        ledger.append({"date": day, "overnight_quantity": prior_quantity, "intraday_quantity": intraday_quantity,
            "closing_quantity": quantity, "overnight_price_move": opening - previous_close,
            "intraday_price_move": close - opening, "overnight_pnl": overnight_pnl, "intraday_pnl": intraday_pnl,
            "modeled_cost": cost, "cash": cash, "equity": equity,
            "closing_invested_fraction": quantity * close / equity if equity else None})
        previous_close, previous_equity = close, equity
    assert quantity == 0
    assert abs(previous_equity / 100000 - 1 - cell["metrics"]["price_return"]) < 1e-10
    assert abs(drawdown - cell["metrics"]["max_drawdown"]) < 1e-10
    return {"daily": ledger, "net_profit": previous_equity - 100000, "drawdown": drawdown,
            "intraday_exposed_sessions": sum(row["intraday_quantity"] > 0 for row in ledger),
            "overnight_exposed_intervals": sum(row["overnight_quantity"] > 0 for row in ledger),
            "mean_closing_invested_fraction": sum(row["closing_invested_fraction"] for row in ledger) / len(ledger),
            "reconstruction_matches_frozen_return_and_drawdown": True}


def exposure_difference(baseline, candidate):
    """Partition observed PnL on common calendar intervals, not counterfactual returns."""
    terms = {"baseline_only": 0.0, "candidate_only": 0.0, "both_quantity_difference": 0.0, "modeled_cost_difference": 0.0}
    daily = []
    if len(baseline["daily"]) != len(candidate["daily"]):
        raise ValueError("common calendar required")
    for a, b in zip(baseline["daily"], candidate["daily"]):
        if a["date"] != b["date"]:
            raise ValueError("common calendar required")
        row = {key: 0.0 for key in terms}
        for phase in ("overnight", "intraday"):
            qa, qb, move = a[phase + "_quantity"], b[phase + "_quantity"], a[phase + "_price_move"]
            key = "both_quantity_difference" if qa and qb else "baseline_only" if qa else "candidate_only"
            row[key] += (qb - qa) * move
        row["modeled_cost_difference"] = a["modeled_cost"] - b["modeled_cost"]
        for key in terms:
            terms[key] += row[key]
        daily.append({"date": a["date"], **row})
    delta = candidate["net_profit"] - baseline["net_profit"]
    assert abs(sum(terms.values()) - delta) < 1e-6
    return {"daily": daily, "components": terms, "net_profit_difference": delta,
            "identity_residual": sum(terms.values()) - delta, "causal_effect_identified": False}


def _delay_summary(signals):
    pairs, folds = [], []
    for symbol, diagnostic in signals.items():
        for year, fold in diagnostic["folds"].items():
            rows = fold["strict_origin_signal_scenario_pairs"]["momentum_hysteresis"]["entry_delay_stress"]
            terms = defaultdict(float)
            for row in rows:
                a, b = row["primary"], row["scenario"]
                if a is None or b is None:
                    pairs.append({"symbol": symbol, "fold": year, **row, "decomposition": None})
                    continue
                q = (a["quantity"] + b["quantity"]) / 2
                components = {"entry_price": -q * (b["entry_reference_price"] - a["entry_reference_price"]),
                    "exit_price": q * (b["exit_reference_price"] - a["exit_reference_price"]),
                    "quantity_path": (b["quantity"] - a["quantity"]) * ((b["exit_reference_price"] - b["entry_reference_price"]) + (a["exit_reference_price"] - a["entry_reference_price"])) / 2,
                    "modeled_cost": a["total_cost"] - b["total_cost"]}
                delta = b["net_profit"] - a["net_profit"]
                assert abs(sum(components.values()) - delta) < 1e-6
                for key, value in components.items():
                    terms[key] += value
                pairs.append({"symbol": symbol, "fold": year, **row, "net_profit_difference": delta,
                    "decomposition": components, "algebraic_not_causal": True})
            folds.append({"symbol": symbol, "fold": year, "pairs": len(rows), "components": dict(terms),
                          "net_profit_difference": sum((row["scenario"]["net_profit"] if row["scenario"] else 0) - (row["primary"]["net_profit"] if row["primary"] else 0) for row in rows)})
    total = {key: sum(row["components"].get(key, 0) for row in folds)
             for key in ("entry_price", "exit_price", "quantity_path", "modeled_cost")}
    return {"pairs": pairs, "folds": folds, "total_components": total,
            "total_net_profit_difference": sum(row["net_profit_difference"] for row in folds),
            "basis": "Sum of six independently reset 100000-CNY accounts, not a combined portfolio. Symmetric reference-price/quantity/cost identity; components are not causal interventions."}


def run_diagnostics(data_root=v4.DEFAULT_DATA):
    from .trade_attribution import diagnose_pair
    from .mechanism_signal_diagnostics import diagnose_signals

    storage = StorageManager()
    registry, store = StrategyRegistry(storage.queue_path), Store(storage.queue_path)
    strategies = registry.list()
    baseline = registry.get(BASELINE)
    if baseline is None:
        raise ValueError("existing registered baseline required")
    receipts = [h["evidence"] for row in strategies for h in row["reproduction_history"]
                if h["evidence"].get("operation") == "mechanism_development_evaluation"]
    sources = {(row["raw_result_path"], row["raw_result_sha256"], row["execution_plan_path"], row["plan_sha256"]) for row in receipts}
    if len(sources) != 1 or len(receipts) != 3:
        raise ValueError("three registered mechanism receipts from one frozen pilot required")
    result_path, result_sha, plan_path, plan_sha = next(iter(sources))
    result, plan = _artifact(result_path, result_sha), _artifact(plan_path, plan_sha)
    proposal = _artifact(plan["proposal_path"], plan["protocol_sha256"])
    old = _artifact(baseline["provenance"]["result_path"], baseline["provenance"]["raw_result_sha256"])
    old_plan = _artifact(baseline["provenance"]["plan_path"], baseline["provenance"]["plan_sha256"])
    cells, strategy_ids = result["cells"], plan["strategy_ids"]
    expected = {(sid, scenario["id"], symbol, year) for sid in strategy_ids for scenario in plan["scenarios"]
                for symbol in plan["scope"]["symbols"] for year in ("2019", "2020", "2021")}
    if (result["backtest_count"] != 72 or result["successful_backtests"] != 72 or old["backtest_count"] != 432
            or len(cells) != 72 or len(expected) != 72
            or {(c["strategy_id"], c["scenario"], c["symbol"], c["fold"]) for c in cells} != expected
            or any(c["execution"]["performed"] is not True for c in cells)
            or result["plan_sha256"] != plan_sha):
        raise ValueError("complete, hash-bound frozen 432+72-cell evidence required")
    for receipt in receipts:
        if receipt["evaluation"] != result["evaluations"][receipt["strategy_id"]]:
            raise ValueError("Registry receipt differs from frozen evaluation")
    for key, filename in (("mechanism_sha256", "research_mechanisms.py"), ("backtest_sha256", "backtest.py")):
        if _sha(Path(__file__).with_name(filename)) != plan["code_fingerprints"][key]:
            raise ValueError("diagnostics require the recorded signal/fill implementation")
    frozen_before = {str(path): _sha(path) for path in (result_path, plan_path, plan["proposal_path"],
        baseline["provenance"]["result_path"], baseline["provenance"]["plan_path"])}
    snapshot = _execution_snapshot(storage)
    fingerprints = {filename: _sha(Path(__file__).with_name(filename)) for filename in
        ("trade_mechanism_research.py", "trade_attribution.py", "mechanism_signal_diagnostics.py", "research_director_v2.py")}
    identity = _identity({"source": result_sha, "v4_source": baseline["provenance"]["raw_result_sha256"], "code": fingerprints})
    previous = store.evidence("trade-diagnostic:" + identity)
    if previous is not None:
        _artifact(previous["artifact_path"], previous["artifact_sha256"])
        return {**previous, "reused": True}
    # The current request authorizes read-only development diagnostics, not reuse of an expired search grant.
    bars, data_evidence = v4._load_development_data(Path(data_root), PermissionManager(v4.DEFAULT_GRANT, DEFAULT_CONSENT), old_plan)
    signals = {symbol: diagnose_signals(rows, [c for c in cells if c["symbol"] == symbol]) for symbol, rows in bars.items()}
    ledgers = {c["effect_key"]: reconstruct_ledger(bars[c["symbol"]], c) for c in cells}
    pairs = []
    for cell in cells:
        if cell["strategy_id"] == BASELINE:
            continue
        control = next(c for c in cells if c["strategy_id"] == BASELINE and
                       all(c[key] == cell[key] for key in ("symbol", "fold", "scenario")))
        attribution = diagnose_pair(bars[cell["symbol"]], control, cell)
        attribution.update(strategy_id=cell["strategy_id"], mechanism=cell["mechanism"],
            observed_calendar_attribution=exposure_difference(ledgers[control["effect_key"]], ledgers[cell["effect_key"]]))
        pairs.append(attribution)
    diagnostic = {"operation": "trade_mechanism_diagnostic", "backtest_count": 0, "new_search": False,
        "strategy_ids": strategy_ids, "source_raw_result_path": result_path, "source_raw_result_sha256": result_sha,
        "source_plan_sha256": plan_sha, "v4_raw_result_sha256": baseline["provenance"]["raw_result_sha256"],
        "code_fingerprints": fingerprints, "data_fingerprints": plan["data_sha256"], "data_evidence": data_evidence,
        "scope": plan["scope"], "independent_validation": False,
        "diagnostic_computations": ["frozen-trade overlap graphs", "signal-state replay without fills", "holding-path excursions", "cash/quantity/equity reconstruction from fixed fills", "algebraic PnL differences"],
        "matching": pairs, "fixed_fill_equity_reconstruction": ledgers,
        "primary_summary": primary_summary(cells, ledgers, pairs),
        "signal_diagnostics": signals, "momentum_delay": _delay_summary(signals),
        "trend_duration_participation": duration_participation(signals, cells, ledgers),
        "trend_filter_baseline_screen": _trend_screen(bars, cells, strategies),
        "provenance_limitations": {"proposal_mechanism_sha256": proposal["code_fingerprints"]["mechanism_sha256"],
            "executed_mechanism_sha256": plan["code_fingerprints"]["mechanism_sha256"],
            "proposal_runtime_same_code": proposal["code_fingerprints"]["mechanism_sha256"] == plan["code_fingerprints"]["mechanism_sha256"],
            "interpretation": "Execution records bind the current diagnostic implementation; original proposal prototype differs. No preserved prototype source establishes complete behavioral equivalence. Contracts/parameters are frozen; do not claim a code-identical proposal replay."},
        "unavailable": ["Unique V4 filtered-candidate trade paths cannot be recovered from aggregate fold returns.",
            "Actual market first executability, intraday high/low ordering, auction/depth/partial fills and causal market effects are not established.",
            "Both-flat intervals mean observed nonparticipation, not proof an independently defined opportunity existed.",
            "Exposure/return standardization and matching are descriptive; no exposure-matched strategy was rerun."]}
    directory = storage.root / "history/artifacts/trade_diagnostics" / identity[:20]
    diagnostic_path = directory / "diagnostic.json"
    diagnostic_sha = v4._immutable_json(diagnostic_path, diagnostic)
    hypotheses = ResearchDirectorV2().propose_trade_mechanisms(diagnostic)
    proposal_record = {"operation": "trade_diagnostic_mechanism_preregistration", "status": "PREREGISTERED_NOT_AUTHORIZED_NOT_TESTED",
        "source_diagnostic_path": str(diagnostic_path), "source_diagnostic_sha256": diagnostic_sha,
        "source_raw_result_sha256": result_sha, "hypotheses": hypotheses, "code_fingerprints": fingerprints,
        "data_sha256": plan["data_sha256"], "actual_new_backtests": 0, "old_budget_reset": False}
    proposal_path = directory / "hypotheses.json"
    proposal_sha = v4._immutable_json(proposal_path, proposal_record)
    memory = ResearchMemory(storage.memory_path)
    for sid in strategy_ids:
        registry.record_diagnostic(sid, {"strategy_id": sid, "operation": "trade_mechanism_diagnostic", "backtest_count": 0,
            "new_search": False, "artifact_path": str(diagnostic_path), "artifact_sha256": diagnostic_sha,
            "source_raw_result_sha256": result_sha})
    registered = []
    for hypothesis in hypotheses:
        sid = "mechanism:" + _identity({"plan": proposal_sha, "name": hypothesis["name"]})[:20]
        registry.register({"strategy_id": sid, "parent_strategy_id": BASELINE, "hypothesis": hypothesis,
            "parameters": {"structure": hypothesis["name"], **hypothesis["parameters"]},
            "risk_contract": hypothesis["risk_contract"], "evaluation_contract": hypothesis["evaluation_contract"],
            "unavailable": ["candidate_performance", "independent_validation"],
            "provenance": {"plan_path": str(proposal_path), "plan_sha256": proposal_sha,
                "raw_result_sha256": result_sha, "raw_result_role": "parent_failure_evidence_only_not_new_candidate_performance",
                "diagnostic_sha256": diagnostic_sha, "candidate_result_sha256": None,
                "code_fingerprints": fingerprints, "data_sha256": plan["data_sha256"], "candidate_data_evaluated": False}})
        registered.append({"strategy_id": sid, "name": hypothesis["name"], "status": "CANDIDATE", "performance_tested": False})
    findings = failure_knowledge(diagnostic)
    for item in findings:
        memory.remember("experience", "strategy-failure:" + diagnostic_sha + ":" + item["id"],
            {"source": {"diagnostic_path": str(diagnostic_path), "sha256": diagnostic_sha}, "claim": item,
             "status": "descriptive_development_evidence_not_general_law"})
    for hypothesis in hypotheses:
        memory.remember("strategy", "trade-hypothesis:" + proposal_sha + ":" + hypothesis["name"],
            {"source": {"plan_path": str(proposal_path), "sha256": proposal_sha}, "claim": hypothesis,
             "status": "preregistered_untested_no_search_authorization"})
    assert frozen_before == {path: _sha(path) for path in frozen_before}
    assert snapshot == _execution_snapshot(storage)
    summary = {"operation": "trade_mechanism_diagnostic", "actual_new_backtests": 0, "new_search": False,
        "source_frozen_backtests": 504, "saved_trades_read": sum(len(c["trades"]) for c in cells),
        "matched_cell_pairs": len(pairs), "artifact_path": str(diagnostic_path), "artifact_sha256": diagnostic_sha,
        "proposal_path": str(proposal_path), "proposal_sha256": proposal_sha, "registered_hypotheses": registered,
        "failure_knowledge_entries": len(findings), "momentum_delay_components": diagnostic["momentum_delay"]["total_components"],
        "frozen_artifacts_unchanged": True, "execution_journals_and_authorizations_unchanged": True,
        "source_budget": {"v4": "432/432", "pilot": "72/72", "reset": False}, "reused": False}
    memory.save("trade-diagnostic:" + identity, "trade_mechanism_diagnostic", {
        "data_version": "existing-frozen-2018-2021-development", "source": result_path,
        "hypothesis": "Describe mechanism failures without counterfactual strategy execution or causal identification",
        "design": {"diagnostic_sha256": diagnostic_sha, "hypotheses_sha256": proposal_sha}, "parameters": {},
        "result": summary, "independent_evaluation": {"status": "not_performed"}, "failure_reason": findings,
        "recommendations": hypotheses, "code_fingerprints": fingerprints, "data_fingerprints": plan["data_sha256"],
        "permission": {"basis": "current_explicit_diagnostic_request", "new_search_authorized": False}})
    store.save_evidence("trade-diagnostic:" + identity, summary)
    return summary


def duration_participation(signals, cells, ledgers):
    """Posthoc duration strata; allocate only actual marked PnL on baseline-held intervals."""
    output = []
    for symbol, signal in signals.items():
        for year, fold in signal["folds"].items():
            own = [c for c in cells if c["symbol"] == symbol and c["fold"] == year and c["scenario"] == "primary"]
            for event in fold["baseline_signal_observations"]:
                trade = event["recorded_baseline_trade"]
                if trade is None:
                    continue
                length = event["posthoc_trend_sessions"]
                bucket = "right_censored" if event["trend_censored_at_fold_end"] else "at_most10" if length <= 10 else "11_to20" if length <= 20 else "above20"
                outcomes = {}
                for cell in own:
                    rows = ledgers[cell["effect_key"]]["daily"]
                    inside = [r for r in rows if trade["entry_date"] <= r["date"] < trade["exit_date"] or (trade["forced_liquidation"] and r["date"] == trade["exit_date"])]
                    overnight = [r for r in rows if trade["entry_date"] < r["date"] <= trade["exit_date"]]
                    outcomes[cell["mechanism"]] = {"gross_mark_pnl_on_baseline_held_intervals": sum(r["intraday_pnl"] for r in inside) + sum(r["overnight_pnl"] for r in overnight),
                        "intraday_overlap_sessions": sum(r["intraday_quantity"] > 0 for r in inside), "baseline_intraday_sessions": len(inside)}
                output.append({"symbol": symbol, "fold": year, "baseline_signal": event["signal_date"],
                    "duration_sessions": length, "duration_bucket": bucket, "baseline_net_profit": trade["net_profit"],
                    "observed_marked_outcomes": outcomes})
    return {"observations": output, "bins": ["at_most10", "11_to20", "above20", "right_censored"],
            "interpretation": "Posthoc strata anchored to observed baseline signals; actual quantity only. Gross marked PnL on baseline-held intervals excludes candidate PnL outside those intervals and does not allocate transaction costs. Not independent episodes, causal controls, full candidate returns or a selection rule."}


def primary_summary(cells, ledgers, pairs):
    output = {}
    for name in sorted({cell["mechanism"] for cell in cells}):
        own = [cell for cell in cells if cell["mechanism"] == name and cell["scenario"] == "primary"]
        matched = [pair for pair in pairs if pair["mechanism"] == name and pair["identity"]["scenario"] == "primary"]
        rows = [row for cell in own for row in ledgers[cell["effect_key"]]["daily"]]
        components = Counter()
        buckets = Counter()
        for pair in matched:
            components.update(pair["observed_calendar_attribution"]["components"])
            for category, values in pair["buckets"].items():
                buckets[category] += values["components"]
        output[name] = {"mean_fold_return": sum(cell["metrics"]["price_return"] for cell in own) / len(own),
            "worst_fold_drawdown": max(cell["metrics"]["max_drawdown"] for cell in own),
            "round_trips": sum(len(cell["trades"]) for cell in own),
            "intraday_exposed_sessions": sum(row["intraday_quantity"] > 0 for row in rows),
            "observed_symbol_sessions": len(rows), "mean_closing_invested_fraction": sum(row["closing_invested_fraction"] for row in rows) / len(rows),
            "sum_account_net_profit": sum(ledgers[cell["effect_key"]]["net_profit"] for cell in own),
            "calendar_difference_components_vs_baseline": dict(components), "matching_component_counts": dict(buckets)}
    return output


def failure_knowledge(diagnostic):
    """Common evidence fields are mandatory even when an explanation remains unverified."""
    delay = diagnostic["momentum_delay"]
    records = [
        {"id": "momentum_delay_clock", "strategy_types": ["momentum_hysteresis"],
         "observation": "The extra-session scenario changes entry, exit clock, T+1 eligibility and subsequent position size, not just purchase price.",
         "supporting_evidence": {"folds": delay["folds"], "cash_difference_components": delay["total_components"]},
         "unverified_explanations": ["An original-signal-anchored exit clock would reduce delay sensitivity outside these folds."],
         "falsifiable_next_hypothesis": "signal_anchored_exit_clock"},
        {"id": "participation_exposure", "strategy_types": ["breakout_retest_reclaim", "momentum_hysteresis", "trend_confirmed"],
         "observation": "Entry confirmation and rearm rules change participation; lower drawdown alone does not identify improved signal quality.",
         "supporting_evidence": {"primary_summary": diagnostic["primary_summary"], "matching_artifact_section": "matching[*].exposure and overlap_components", "signal_artifact_section": "signal_diagnostics.*.folds", "trend_screen": diagnostic["trend_filter_baseline_screen"]},
         "unverified_explanations": ["Lower market exposure explains most drawdown reduction; no exposure-matched causal control was executed.", "Replacing forced time exits may retain persistent trends."],
         "falsifiable_next_hypothesis": "structure_failure_exit"},
        {"id": "range_sparse", "strategy_types": ["range_downside_reclaim"],
         "observation": "Sparse frozen signals must be separated from warm-up, execution and implementation failures; zero fills are not evidence that mean reversion never works.",
         "supporting_evidence": {"primary_trade_distribution": [{key: row[key] for key in ("symbol", "fold", "trade_count")} for signal in diagnostic["signal_diagnostics"].values() for row in signal["range_trade_distribution"] if row["scenario"] == "primary"],
             "zero_fold_signal_funnels": [{"symbol": signal["symbol"], "fold": year, "counts": fold["mechanisms"]["range_downside_reclaim"]["counts"], "events": fold["mechanisms"]["range_downside_reclaim"]["events"]} for signal in diagnostic["signal_diagnostics"].values() for year, fold in signal["folds"].items() if not fold["mechanisms"]["range_downside_reclaim"]["scenarios"]["primary"]["trades"]]},
         "unverified_explanations": ["The flat-regime restriction plus short reclaim lifetime excludes economically useful recoveries; threshold relaxation was not tested.", "Same-bar rearm semantics and prototype/runtime version differences warrant separate implementation review."],
         "falsifiable_next_hypothesis": "A separately frozen range-episode implementation must reproduce the current trace before any economically different rule is considered."}]
    for row in records:
        row.update(market=["sh.510300", "sh.510500"], time_range=["2019-01-01", "2021-12-31"],
            supporting_source_sha256=diagnostic["source_raw_result_sha256"], evidence_strength="strong accounting/trace consistency; weak generalization and no identified market causality",
            confounders=["development data previously revealed", "correlated ETFs and overlapping market episodes", "fixed holding exits and path-dependent position sizes", "raw prices exclude distributions", "daily fill proxy not real execution", "matching convention and prototype/runtime provenance gap"],
            universal_trading_law=False)
    return records
