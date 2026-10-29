"""Evidence-derived V3 opportunities; no model-generated code or data-right expansion."""
from __future__ import annotations

import hashlib
import json

WINDOWS = [["2018-01-01", "2021-12-31"], ["2023-01-01", "2023-12-31"]]


def _id(kind: str, sources: list[str], facts: dict) -> str:
    body = json.dumps({"kind": kind, "sources": sorted(sources), "facts": facts},
                      sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(body.encode()).hexdigest()[:24]


def _finding_sources(row: dict) -> list[str]:
    result = row.get("result", {})
    critic = row.get("independent_evaluation", {})
    values = [row.get("task_id", "")]
    for key in ("raw_result_sha256", "critic_sha256"):
        if row.get(key):
            values.append(row[key])
    knowledge = row.get("evidence_sources")
    if isinstance(knowledge, list):
        values.extend(str(item) for item in knowledge if item)
    return list(dict.fromkeys(str(value) for value in values if value))


def _valid_low_count_finding(row: dict) -> dict | None:
    if row.get("kind") != "volatility_regime_diagnostic":
        return None
    critic = row.get("independent_evaluation")
    if not isinstance(critic, dict) or critic.get("status") != "reject" or not isinstance(critic.get("checks"), dict):
        return None
    failure = critic["checks"].get("failure_conditions")
    data_quality = critic["checks"].get("data_quality")
    reasons = failure.get("reasons") if isinstance(failure, dict) else None
    if (not isinstance(failure, dict) or failure.get("verdict") != "fail"
            or not isinstance(reasons, list) or not any("count" in str(reason).lower() for reason in reasons)
            or not isinstance(data_quality, dict) or data_quality.get("verdict") not in {"pass", "caution"}):
        return None
    result = row.get("result")
    evaluation = result.get("evaluation") if isinstance(result, dict) else None
    if not isinstance(result, dict) or not isinstance(evaluation, dict) or evaluation.get("independent_oos_evidence") is not False:
        return None
    groups = result.get("result")
    if not isinstance(groups, dict) or set(groups) != {"sh.510300", "sh.510500"}:
        return None
    counts = {}
    for symbol, values in groups.items():
        if not isinstance(values, dict):
            return None
        high, low = values.get("high_count"), values.get("low_count")
        if type(high) is not int or type(low) is not int or min(high, low) < 0:
            return None
        counts[symbol] = {"high": high, "low": low}
    if not any(group[name] < 3 for group in counts.values() for name in ("high", "low")):
        return None
    return {"counts": counts, "result": result}


class ResearchOpportunityEngineV3:
    """Translate concrete memory/Critic/data-quality signals into ranked typed opportunities."""

    def propose(self, history: list[dict], knowledge: list[dict]) -> list[dict]:
        candidates = []
        existing = {row.get("research_direction") for row in history}
        existing |= {row.get("signature") for row in knowledge if row.get("category") == "experience"}
        completed = {(row.get("design", {}).get("experiment_type"),
                      row.get("design", {}).get("source_finding", {}).get("task_id"))
                     for row in history if isinstance(row.get("design"), dict)
                     and isinstance(row["design"].get("source_finding"), dict)}
        theories = [row for row in knowledge if row.get("category") == "theory"]
        literature = [row.get("source_url") or row.get("signature") for row in theories
                      if row.get("source_url") or row.get("signature")]
        findings = [row for row in history if _valid_low_count_finding(row)]
        if findings:
            finding = findings[-1]
            info = _valid_low_count_finding(finding)
            counts = info["counts"]
            total = {symbol: value["high"] + value["low"] for symbol, value in counts.items()}
            sources = list(dict.fromkeys(_finding_sources(finding) + literature))
            facts = {"counts": counts, "minimum_group_n": 3}
            candidate_id = _id("robustness_falsification", sources, facts)
            if candidate_id not in existing and ("robustness_falsification", finding["task_id"]) not in completed:
                candidates.append({
                    "id": candidate_id,
                    "kind": "research_experiment_v3",
                    "experiment_type": "robustness_falsification",
                    "task_kind": "validation_regime_diagnosis",
                    "hypothesis": {
                        "statement": "The previously counted 10-session breakout labels contain overlapping event windows, reducing the effective number of independent episodes.",
                        "mechanism": "Nearby breakout events can share the same forward-return sessions and therefore are not independent observations.",
                        "falsification": "No two event windows overlap under the frozen 10-trading-session interval rule.",
                        "metrics": ["event_count", "overlapping_interval_pairs", "greedy_nonoverlap_count"],
                        "evidence_sources": sources,
                    },
                    "scope": {"symbols": ["sh.510300", "sh.510500"], "windows": WINDOWS},
                    "source_finding": {"task_id": finding["task_id"], "critic_sha256": finding.get("critic_sha256"),
                                       "raw_result_sha256": finding.get("raw_result_sha256"),
                                       "counts": counts},
                    "availability_counts": total,
                    "literature_context": literature,
                    "value": 5, "information_gain": 4, "cost": 1,
                    "data_feasible": all(n >= 3 for n in total.values()),
                    "feasibility_reason": ("Existing frozen-window event counts support a descriptive overlap audit; this cannot repair the underpowered regime hypothesis."
                                           if all(n >= 3 for n in total.values()) else "Fewer than three prior events in a symbol; do not infer overlap structure."),
                })

            # A fresh independent replication is retained as a blocked opportunity, never redirected to the revealed test.
            replicate_sources = _finding_sources(finding)
            replicate_facts = {"independent_window_required": True, "current_scope_ends": "2023-12-31"}
            replicate_id = _id("independent_window_replication", replicate_sources, replicate_facts)
            if replicate_id not in existing:
                candidates.append({
                    "id": replicate_id, "kind": "data_request_v3",
                    "experiment_type": "independent_window_replication", "task_kind": None,
                    "hypothesis": {
                        "statement": "The observed low-count regime result replicates in a genuinely untouched, independently authorized future window.",
                        "mechanism": "An independent window can distinguish a stable pattern from a 2023-specific observation.",
                        "falsification": "The preregistered effect is absent in a newly authorized independent window, or minimum sample requirements are unmet.",
                        "metrics": ["group_event_counts", "high_minus_low_forward_return"],
                        "evidence_sources": list(dict.fromkeys(replicate_sources + literature)),
                    },
                    "scope": {"data_access": "none", "requires_new_independent_window": True},
                    "source_finding": {"task_id": finding["task_id"], "counts": counts},
                    "value": 5, "information_gain": 5, "cost": 5,
                    "data_feasible": False,
                    "feasibility_reason": "No untouched window is present in the existing grant; 2024–2025 remains barred and is not a candidate data source.",
                })

        # The V2 source-quality finding is not silently interpreted as a permission to fetch or infer missing ledgers.
        for row in history:
            result = row.get("result", {})
            if (row.get("kind") != "official_event_review" or not isinstance(result, dict)
                    or result.get("adjusted_series_reconciles") is not False):
                continue
            sources = _finding_sources(row)
            facts = {"reason": row.get("failure_reason", "unresolved adjustment")}
            candidate_id = _id("corporate_action_reconciliation", sources, facts)
            if candidate_id in existing:
                continue
            candidates.append({
                "id": candidate_id, "kind": "data_request_v3",
                "experiment_type": "corporate_action_reconciliation", "task_kind": None,
                "hypothesis": {
                    "statement": "An independently sourced shares and adjustment ledger can reconcile the 510500 adjusted-price discontinuity.",
                    "mechanism": "Cash reference-price agreement alone does not identify the adjusted-price factor or share ledger.",
                    "falsification": "An authoritative complete ledger fails to reconcile the series.",
                    "metrics": ["adjustment_factor_residual", "ledger_completeness"],
                    "evidence_sources": sources + literature,
                },
                "scope": {"data_access": "none", "requires_independent_issuer_ledger": True},
                "source_finding": {"task_id": row["task_id"], "failure_reason": facts["reason"]},
                "value": 4, "information_gain": 4, "cost": 4,
                "data_feasible": False,
                "feasibility_reason": "No independently verified complete issuer/share ledger is available or authorized; existing adjustment-release task remains blocked.",
            })
        return candidates

    def rank(self, history: list[dict], knowledge: list[dict], permission_manager) -> list[dict]:
        ranked = []
        for candidate in self.propose(history, knowledge):
            candidate = dict(candidate)
            candidate["permission"] = {"allowed": False, "reason": candidate["feasibility_reason"]}
            handler = candidate["experiment_type"] in {
                "descriptive_condition", "time_series_prediction_control",
                "strategy_cost_sensitivity", "market_state_condition", "robustness_falsification"}
            if candidate["data_feasible"] and handler:
                decision = permission_manager.check({
                    "name": candidate["task_kind"], "payload": candidate["scope"]})
                candidate["permission"] = decision
            candidate["preflight"] = {
                "handler_registered": handler,
                "data_feasible": candidate["data_feasible"],
                "permission_allowed": candidate["permission"].get("allowed") is True,
                "reason": (candidate["permission"].get("reason") if candidate["data_feasible"] and handler
                           else candidate["feasibility_reason"]),
            }
            candidate["eligible"] = (handler and candidate["data_feasible"]
                                      and candidate["permission"].get("allowed") is True)
            candidate["score"] = candidate["value"] * 3 + candidate["information_gain"] * 4 - candidate["cost"] * 2
            candidate["score_components"] = {"research_value": candidate["value"],
                                              "evidence_increment": candidate["information_gain"],
                                              "cost": candidate["cost"]}
            ranked.append(candidate)
        return sorted(ranked, key=lambda row: (-row["score"], row["id"]))
