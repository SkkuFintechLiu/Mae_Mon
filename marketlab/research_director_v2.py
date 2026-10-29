"""Evidence-ranked, bounded hypothesis proposals; no return maximization or test peeking."""
from __future__ import annotations

from collections import Counter
import hashlib
import json
from pathlib import Path


WINDOWS = [["2018-01-01", "2021-12-31"], ["2023-01-01", "2023-12-31"]]


def _identifier(kind, sources):
    body = json.dumps({"kind": kind, "sources": sorted(sources)}, sort_keys=True).encode()
    return hashlib.sha256(body).hexdigest()[:20]


class ResearchDirectorV2:
    def select_price_formation_followup(self, completed):
        """One finite execution-proxy followup, never a strategy or market-search grant."""
        from .price_formation_learning import TASKS
        evidence = [item for item in completed if item["name"] in TASKS[:3]
                    and item["result"].get("market_data_read")
                    and item["result"].get("status") == "DESCRIPTIVE_OBSERVATION"
                    and any(r.get("question") == TASKS[3] for r in item["result"].get("recommendations", []))]
        done = any(item["name"] == TASKS[3] for item in completed)
        selected = None
        if evidence and not done:
            selected = {"name": TASKS[3], "parent_name": evidence[0]["name"],
                        "question": "相邻会话开盘差怎样限制延迟成交模拟？",
                        "scope": "fixed 2019-2021 daily-open descriptive proxy, not fills or impact",
                        "max_tasks": 1}
        return {"selected": selected, "new_search_authorized": False,
                "strategy_signal_created": False,
                "limitations": ["Daily OHLCV cannot identify spread, depth, order pressure or participant motives."],
                "stop": "After the finite execution-proxy question, require new evidence rather than inventing signals."}

    def select_market_learning_followup(self, mechanism, cash_timing=None):
        """Select one finite accounting question from verified evidence, not new strategies."""
        if (mechanism.get("knowledge_id") != "etf-corporate-actions-wealth-v1"
                or mechanism.get("evidence_state", {}).get("numeric_checks") != "DETERMINISTIC_VERIFIED"):
            raise ValueError("verified issuer/accounting mechanism evidence required")
        examples = mechanism.get("cash_examples", [])
        selected = None
        if examples and cash_timing is None:
            selected = {"name": "market_learning_dividend_cash_availability",
                        "question": "公告分红权益何时成为可交易现金，提前再投资会虚增多少购买力？",
                        "evidence": [e["event_id"] for e in examples],
                        "conditions": "existing verified cash notices and parent illustration; no new quotes/backtests",
                        "max_tasks": 1}
        return {"selected": selected, "new_search_authorized": False,
                "selection_scope": "Verified parent source set and existing local handlers only; missing means not established here, not an exhaustive absence proof.",
                "deferred": [
                    {"question": "流动性与真实交易执行", "status": "INCONCLUSIVE",
                     "missing": "authorized order book/quotes and actual timestamped fills; daily bars cannot identify spread or impact"},
                    {"question": "利率与资产定价", "status": "INCONCLUSIVE",
                     "missing": "aligned licensed point-in-time yields and cash-flow/valuation observations"},
                    {"question": "金融机构资产负债表与信用扩张", "status": "INCONCLUSIVE",
                     "missing": "dated bank balance-sheet and credit-flow evidence"},
                    {"question": "参与者行为、波动率与风险暴露", "status": "INCONCLUSIVE",
                     "missing": "identified participant/position/flow evidence and a separate frozen empirical protocol"}],
                "stop": "No further executable evidence-backed question in this bounded selection after cash timing; do not manufacture hypotheses."}

    def resume_registry(self, registry, memory, permission_manager=None) -> dict:
        """Recover a proposal from frozen V4 evidence, never an executable search."""
        entries = [row for row in registry.list() if row.get("raw_result") is not None]
        if (len(entries) != 72 or len({row["candidate_id"] for row in entries}) != 72
                or Counter(row["status"] for row in entries) != {"BASELINE": 1, "REJECTED": 71}):
            raise ValueError("complete frozen V4 Registry required")
        source = entries[0]["provenance"]
        plan_raw = Path(source["plan_path"]).read_bytes()
        result_raw = Path(source["result_path"]).read_bytes()
        plan_hash = hashlib.sha256(plan_raw).hexdigest()
        result_hash = hashlib.sha256(result_raw).hexdigest()
        if plan_hash != source["plan_sha256"] or result_hash != source["raw_result_sha256"]:
            raise ValueError("frozen V4 artifact hash changed")
        plan, result = json.loads(plan_raw), json.loads(result_raw)
        specs = {row["candidate_id"]: row for row in plan["candidates"]}
        results = {row["candidate_id"]: row for row in result["candidates"]}
        candidate_ids = {row["candidate_id"] for row in entries}
        history = {row["task_id"]: row for row in memory.history()}
        if (plan.get("schema_version") != 4 or result.get("plan_sha256") != plan_hash
                or plan["search"]["candidate_count"] != 72
                or plan["resource_budget"]["max_candidates"] != 72
                or plan["search"]["backtest_cap"] != 432
                or plan["resource_budget"]["max_backtests"] != 432
                or result.get("backtest_count") != 432
                or result.get("candidate_count") != 72
                or len(plan["candidates"]) != 72 or len(result["candidates"]) != 72
                or len(specs) != 72 or len(results) != 72
                or set(specs) != candidate_ids or set(results) != candidate_ids
                or sum(len(row["folds"]) for row in results.values()) != 432
                or result.get("eligible_candidate_ids") != []
                or result.get("selected_candidate_id") != result.get("baseline_candidate_id")):
            raise ValueError("V4 search budget cannot be verified as exhausted")
        for row in entries:
            provenance = row["provenance"]
            task_id = provenance.get("memory_task_id")
            if (provenance["plan_sha256"] != plan_hash
                    or provenance["raw_result_sha256"] != result_hash
                    or provenance.get("memory_association") != "verified"
                    or not task_id or task_id not in history
                    or history[task_id].get("plan_sha256") != plan_hash
                    or history[task_id].get("raw_result_sha256") != result_hash
                    or history[task_id].get("parameters") != specs[row["candidate_id"]]["parameters"]
                    or history[task_id].get("result") != results[row["candidate_id"]]
                    or row["frozen_spec"] != specs[row["candidate_id"]]
                    or row["raw_result"] != results[row["candidate_id"]]
                    or row["status"] != ("BASELINE" if row["candidate_id"] == result["baseline_candidate_id"] else "REJECTED")):
                raise ValueError("Registry and persisted Memory do not match frozen V4 evidence")
        failures = dict(sorted(Counter(reason for row in entries if row["status"] == "REJECTED"
                                       for reason in row["rejection_reasons"]).items()))
        direction = _identifier("breakout_retest_reclaim_proposal", [plan_hash, result_hash])
        proposal = {
            "id": direction, "status": "EXHAUSTED_RESEARCH_BUDGET",
            "kind": "breakout_retest_reclaim_proposal", "eligible": False,
            "strategy_count": 72, "baseline_id": result["baseline_candidate_id"],
            "independent_new_window": False, "new_search_authorized": False,
            "blockers": ["V4 candidate budget exhausted at 72/72 and backtest budget at 432/432.",
                         "No separately attested untouched independent window is available.",
                         "No explicit authorization or frozen budget exists for a new search."],
            "budget": {"candidates_used": 72, "candidate_cap": 72,
                       "backtests_used": 432, "backtest_cap": 432},
            "evidence": {"plan_sha256": plan_hash, "raw_result_sha256": result_hash,
                         "registry_candidates": 72, "memory_records_verified": 72,
                         "rejection_reason_counts": failures,
                         "causal_attribution": "Observed gate failures are not a causal explanation of strategy losses."},
            "hypothesis": {
                "statement": "A later retest and reclaim of a breakout level might reduce false entries, at the cost of participation and complexity; this different mechanism is untested.",
                "mechanism": "Predeclare breakout, later retest, reclaim and next-bar entry event ordering; do not retune the exhausted neighbor grid.",
                "falsification": "Reject if preregistered after-cost baseline-relative return, drawdown, stability, trade-count or untouched independent evaluation gates fail.",
                "evidence_sources": [plan_hash, result_hash]},
            "freeze_preconditions": {
                "signal": "Freeze causal breakout/retest/reclaim timing, reference price, tolerance, expiry, next-bar fills and synthetic no-lookahead tests before evaluation.",
                "cost": "Freeze commission, slippage, lot size and fill assumptions before any performance run.",
                "risk": "Freeze exposure, exits, drawdown and sample-size gates relative to the existing baseline.",
                "search": "Obtain a separate explicit grant and freeze a finite candidate/backtest budget, selection protocol and multiple-testing corrections; V4 72/72 and 432/432 cannot be reused.",
                "untouched_data": "Document local data provenance and adjustment quality; separately authorize and attest a genuinely untouched independent window, not 2023 diagnostic or 2024-2025 revealed data."},
            "permission": {"allowed": False, "reason": "V4 budget exhausted; proposal is not a new-search authorization"},
        }
        prior = next((row for row in memory.recall("experience")
                      if row["signature"] == direction), None)
        if prior and prior.get("claim") != proposal:
            raise ValueError("persisted director decision conflicts with frozen evidence")
        memory.remember("experience", direction, {
            "source": {"plan_sha256": plan_hash, "raw_result_sha256": result_hash},
            "claim": proposal, "status": "proposal_only_no_optimization_or_independent_evaluation",
        })
        return proposal

    def propose_trade_mechanisms(self, diagnostic: dict) -> list[dict]:
        """Preregister two economic mechanisms from actual trade attribution; authorize nothing."""
        if (diagnostic.get("operation") != "trade_mechanism_diagnostic"
                or diagnostic.get("backtest_count") != 0 or diagnostic.get("new_search") is not False
                or not diagnostic.get("source_raw_result_sha256") or not diagnostic.get("momentum_delay", {}).get("pairs")):
            raise ValueError("actual frozen-trade diagnostic evidence required")
        common_risk = {"role": "A7", "long_only": True, "leverage": False, "max_exposure_fraction": 0.95,
            "reserve_ratio": 0.05, "lot_size": 100, "t_plus_one": True, "worst_fold_drawdown_ceiling": 0.20,
            "execution": "next supplied eligible open, original 10%-open proxy; no intraday fill assumption",
            "costs": {"commission_rate": 0.0003, "min_commission": 5.0, "slippage_bps": 5},
            "stop": "Stop numerical, data, contract or lookahead errors; report failed cells, never silently retry or retune.",
            "gap_risk": "Close-time stops and the 20% rejection ceiling do not guarantee loss protection."}
        common_evaluation = {"role": "A8", "minimum_round_trips_per_symbol": 3, "minimum_round_trips_per_fold": 1,
            "development_folds": [[f"{y}-01-01", f"{y}-12-31"] for y in (2019, 2020, 2021)],
            "warmup_only": ["2018-01-01", "2018-12-31"],
            "scenarios": [{"id": "primary", "slippage_bps": 5, "extra_entry_delay_sessions": 0},
                          {"id": "cost_stress", "slippage_bps": 10, "extra_entry_delay_sessions": 0},
                          {"id": "entry_delay_stress", "slippage_bps": 5, "extra_entry_delay_sessions": 1}],
            "falsification": "Reject development support if any scenario has mean fold price return below its matched control, worst-fold drawdown above control or20%, or fails the mechanism-specific prediction. Insufficient sample => inconclusive, never accepted.",
            "comparison": "Independent100000-CNY symbol-fold accounts; report every fold, trade matching, exposure, cost and nonunique differences. No scenario selection.",
            "multiplicity": "Exactly2 hypotheses,1 fixed rule each; no grid, retries, selector or p-value claim. Previously revealed development data cannot supply confirmatory inference.",
            "promotion": "At most development support; independent validation and any inferential test require a separately preregistered, quality-cleared untouched window and dependence/power/multiplicity plan before access.",
            "authorization": "No new backtests authorized by this preregistration."}
        feasibility = {"development_ohlc_available": True, "observations": diagnostic["data_evidence"],
            "data_fingerprints": diagnostic["data_fingerprints"], "independent_window_available": False,
            "real_execution_validated": False, "dividend_total_return_available": False,
            "validation_conditions": ["Separate explicit finite budget before any actual candidate evaluation.",
                "Version-bind signal, exit and adapter sources before data performance access; synthetic causal, T+1, terminal and gap tests must pass.",
                "Preserve all504 frozen runs, rejected rules and old gates; do not use2022,2023 or2024-2025 for selection.",
                "Independent validation requires documented untouched data, rights, point-in-time calendar/actions and effective-sample/power assessment."],
            "investment_decision": "Worth a bounded mechanism study, not a new search now; validation remains blocked."}
        source = diagnostic["source_raw_result_sha256"]
        return [
            {"name": "structure_failure_exit", "status": "PREREGISTERED_UNTESTED", "source_raw_result_sha256": source,
             "economic_mechanism": "A sustained breakout may outlast the fixed20-session exit. Keep the original entry but leave when its support structure fails, rather than recycling exposure solely because a holding clock expires.",
             "parameters": {"entry": "original20-close breakout", "entry_support": "max of20 closes strictly before the entry signal",
                 "exit": "close below max(frozen entry_support, minimum of10 lows strictly before current close); execute next eligible open",
                 "fixed_time_exit": None, "terminal": "same labelled end-of-fold valuation convention"},
             "applicable_environment": "Persistent directional trends; may increase exposure and lose more during overnight reversals.",
             "risk_contract": {**common_risk, "exit_contract": "Frozen signal support plus causal10-low structure; no20-session time exit or hidden replacement holding parameter.",
                 "duration_risk": "No fixed time cap; report duration tails, exposure and blocked exits explicitly."},
             "evaluation_contract": {**common_evaluation, "control": "registered20/10/20 baseline",
                 "mechanism_prediction": "For baseline max-holding exits, candidate captures positive post-exit continuation net of additional costs, with aggregate mean return strictly higher and drawdown no worse under every fixed scenario; otherwise reject.",
                 "required_diagnostics": ["time-exit cohorts", "post-exit attribution", "exposure days", "structure-failure stop gaps", "many-to-many matching disclosure"]},
             "data_feasibility": {**feasibility, "adapter_ready": False,
                 "missing_implementation": "Pure causal exit-signal adapter and event-anchored support ledger require implementation/testing, not performance now."}},
            {"name": "signal_anchored_exit_clock", "status": "PREREGISTERED_UNTESTED", "source_raw_result_sha256": source,
             "economic_mechanism": "The economic horizon belongs to the information event, not a delayed fill. An entry delay must not silently extend the scheduled exit into a different price move.",
             "supporting_evidence": diagnostic["momentum_delay"]["total_components"],
             "parameters": {"entry": "unchanged frozen60-session5% three-close momentum hysteresis",
                 "time_exit": "20th supplied session after the ORIGINAL close-time signal, not after fill; schedule at preceding close",
                 "protective_exit": "unchanged10-low close, next open; original T+1 always wins",
                 "stale_entry": "cancel if no T+1-safe nonterminal execution exists before anchored expiry",
                 "origin": "restore before the extra-session shift; never use shifted scheduling date as information date"},
             "applicable_environment": "Momentum episodes whose reversal risk grows with signal age; cannot repair already late information or guarantee better fills.",
             "risk_contract": {**common_risk, "max_horizon_sessions_from_signal": 20,
                 "exit_priority": "10-low protective signal or anchored time exit, whichever first; T+1 and blocked-open retries disclosed."},
             "evaluation_contract": {**common_evaluation, "control": "original frozen momentum_hysteresis in each matched scenario",
                 "mechanism_prediction": "The delay-scenario mean return must strictly exceed original delayed momentum and its primary-to-delay deterioration must be smaller, without weakening risk or sample gates; also report20/10/20 baseline non-inferiority, never claim a winner merely by improving a losing control.",
                 "required_diagnostics": ["original-signal17-cohort matching", "entry vs exit vs size vs cost identity", "T+1 exit conflicts", "anchored-expiry cancellations"]},
             "data_feasibility": {**feasibility, "adapter_ready": False,
                 "missing_implementation": "Entry-origin and anchored exit-schedule adapter; synthetic delay/T+1/expiry tests required before any performance run."}}]

    def propose(self, history: list[dict], knowledge: list[dict]) -> list[dict]:
        """Mine unresolved observations and methods, not ranked backtest returns."""
        candidates = []
        prior_ids = {row.get("research_direction") for row in history}
        prior_ids |= {row.get("signature") for row in knowledge if row.get("category") == "experience"}
        source_methods = [row for row in knowledge if row.get("category") == "theory"]
        method_urls = [row.get("source_url") for row in source_methods if row.get("source_url")]
        for row in history:
            kind = row.get("kind")
            results = row.get("result", {})
            if kind == "official_event_review" and results.get("adjusted_series_reconciles") is False:
                sources = [row["task_id"]]
                direction = _identifier("510500_test_quality_release", sources)
                candidates.append({"id": direction, "kind": "510500_test_quality_release",
                    "hypothesis": {"statement": "510500 adjusted-price factor can be reconciled to official cash/share actions.",
                                   "evidence_sources": sources, "mechanism": "Cash reference-price matches, qfq/hfq scale does not.",
                                   "falsification": "No documented factor or share ledger reconciles the discontinuity.",
                                   "metrics": ["adjustment_factor_residual"]},
                    "scope": {"symbols": ["sh.510500"], "windows": [["2024-01-01", "2025-12-31"]]},
                    "value": 5, "information_gain": 5, "cost": 4, "data_feasible": False,
                    "feasibility_reason": "BaoStock algorithm and issuer shares ledger unavailable; revealed test remains frozen."})
            if kind == "validation_cost_sensitivity" and isinstance(results, dict):
                observed = [x.get("price_return") for x in results.get("0", {}).values()
                            if isinstance(x, dict)]
                if observed and all(value is not None and value < 0 for value in observed):
                    sources = [row["task_id"]]
                    direction = _identifier("execution_cost_causality_review", sources)
                    candidates.append({"id": direction, "kind": "execution_cost_causality_review",
                        "hypothesis": {"statement": "Negative zero-slippage validation results require a mechanism beyond modeled execution costs.",
                                       "evidence_sources": sources, "mechanism": "Removing one cost cannot explain remaining strategy losses.",
                                       "falsification": "A verified cash-flow or fill correction reverses the loss.",
                                       "metrics": ["zero_slippage_price_return", "independent_fill_validation"]},
                        "scope": {"symbols": ["sh.510300", "sh.510500"], "windows": [["2023-01-01", "2023-12-31"]]},
                        "value": 3, "information_gain": 2, "cost": 4, "data_feasible": False,
                        "feasibility_reason": "No independent fill/dividend evidence; repeating cost grid adds no information."})
            if kind == "validation_regime_diagnosis" and isinstance(results, dict):
                observed = [x for x in results.values() if isinstance(x, dict) and
                            x.get("breakout_next_10_close_mean") is not None]
                if len(observed) < 2 or not all(x["breakout_next_10_close_mean"] < 0 for x in observed):
                    continue
                sources = [row["task_id"]]
                direction = _identifier("volatility_regime_diagnostic", sources)
                candidates.append({"id": direction, "kind": "volatility_regime_diagnostic",
                    "hypothesis": {"statement": "Weak 2023 breakout follow-through is concentrated in higher prior volatility regimes.",
                                   "evidence_sources": sources + method_urls,
                                   "mechanism": "Noisy short-term moves may trigger breakouts without persistent trend; literature methods only inform validation discipline, not this claim.",
                                   "falsification": "High-volatility breakout follow-through is not lower than low-volatility follow-through, or either group lacks three observations.",
                                   "metrics": ["high_minus_low_10_session_forward_close", "group_event_counts"]},
                    "scope": {"symbols": ["sh.510300", "sh.510500"], "windows": WINDOWS},
                    "value": 4, "information_gain": 4, "cost": 1, "data_feasible": True,
                    "feasibility_reason": "Existing frozen local raw train/validation bars; 2023 already revealed, diagnostic only."})
        prior_research = next((row for row in reversed(history)
                               if row.get("task_id") and row.get("hypothesis")), None)
        if prior_research:
            for row in source_methods:
                source = row.get("source_url") or row.get("signature")
                if not source:
                    continue
                sources = [prior_research["task_id"], source]
                direction = _identifier("literature_method_appraisal", sources)
                title = str(row.get("title") or "learned method")[:120]
                candidates.append({"id": direction, "kind": "literature_method_appraisal",
                    "hypothesis": {
                        "statement": f"Can the method in {title!r} be checked against a prior finding using only frozen evidence and no expanded data scope?",
                        "evidence_sources": sources,
                        "mechanism": "A method's assumptions and required evidence determine whether it can independently review a prior finding.",
                        "falsification": "Reject applicability if required assumptions/data are unavailable or the review cannot be independently reproduced.",
                        "metrics": ["assumption_coverage", "reproducibility_verdict"]},
                    "scope": {"research_id": prior_research["task_id"], "data_access": "none"},
                    "value": 3, "information_gain": 3, "cost": 2, "data_feasible": False,
                    "feasibility_reason": "Proposal only: no handler or permission exists for literature method appraisal."})
                method = " ".join(str(row.get(key) or "") for key in ("title", "claim", "method")).lower()
                if "bootstrap" in method or "data snoop" in method or "multiple" in method:
                    sources = [source]
                    direction = _identifier("independent_holdout_method_review", sources)
                    candidates.append({"id": direction, "kind": "independent_holdout_method_review",
                        "hypothesis": {"statement": "A snooping-corrected independent evaluation would change confidence in earlier strategy comparisons.",
                                       "evidence_sources": sources, "mechanism": "Multiple comparisons inflate apparent significance.",
                                       "falsification": "Independent corrected evaluation preserves a prespecified claim.",
                                       "metrics": ["multiplicity_adjusted_significance"]},
                        "scope": {"symbols": ["sh.510300", "sh.510500"], "windows": WINDOWS},
                        "value": 4, "information_gain": 5, "cost": 5, "data_feasible": False,
                        "feasibility_reason": "No untouched independent holdout; do not recycle the revealed ETF test."})
        unique = {candidate["id"]: candidate for candidate in candidates if candidate["id"] not in prior_ids}
        return list(unique.values())

    def rank(self, history, knowledge, permission_manager):
        ranked = []
        for candidate in self.propose(history, knowledge):
            task = {"name": candidate["kind"], "payload": candidate["scope"]}
            verdict = permission_manager.check(task)
            candidate = {**candidate, "permission": verdict,
                         "score": candidate["value"] * 3 + candidate["information_gain"] * 4
                                  + (6 if candidate["data_feasible"] else 0) - candidate["cost"] * 2,
                         "eligible": candidate["data_feasible"] and verdict["allowed"]}
            ranked.append(candidate)
        ranked.sort(key=lambda item: (-item["score"], item["id"]))
        return ranked

    def choose(self, history, knowledge, permission_manager):
        return next((item for item in self.rank(history, knowledge, permission_manager) if item["eligible"]), None)
