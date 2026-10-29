"""Experiment-spec V3 critic, read-only and independent of executor implementation."""
from __future__ import annotations

import hashlib
import json
import math
import re

_SHA = re.compile(r"^[0-9a-f]{64}$")


def _check(verdict: str, reason: str) -> dict:
    return {"verdict": verdict, "reasons": [reason]}


def evaluate_experiment_v3(plan: dict, raw: dict, provenance: dict,
                            permission: dict, history: list[dict] | None = None) -> dict:
    """Critique frozen V3 output without importing or invoking an experiment handler."""
    if (type(plan) is not dict or type(raw) is not dict or type(provenance) is not dict
            or type(permission) is not dict or history is not None
            and (type(history) is not list or any(type(row) is not dict for row in history))):
        raise ValueError("V3 Critic inputs must be dictionaries and optional list of records")
    try:
        plan_sha256 = hashlib.sha256((json.dumps(plan, ensure_ascii=False, sort_keys=True, indent=2,
                                               allow_nan=False) + "\n").encode("utf-8")).hexdigest()
    except (TypeError, ValueError):
        plan_sha256 = None
    checks = {}
    frozen_permission = plan.get("permission") if isinstance(plan.get("permission"), dict) else {}
    allowed = (permission.get("allowed") is True and frozen_permission.get("allowed") is True
               and permission == frozen_permission)
    availability = plan.get("data_availability") if isinstance(plan.get("data_availability"), dict) else {}
    fingerprints = availability.get("raw_sha256")
    projected = availability.get("projected_sha256")
    if (not allowed or not isinstance(fingerprints, dict) or set(fingerprints) != {"sh.510300", "sh.510500"}
            or not all(isinstance(value, str) and _SHA.fullmatch(value) for value in fingerprints.values())
            or not isinstance(projected, dict) or set(projected) != set(fingerprints)
            or not all(isinstance(value, str) and _SHA.fullmatch(value) for value in projected.values())
            or raw.get("data_fingerprints") != fingerprints
            or raw.get("projected_fingerprints") != projected
            or not isinstance(raw.get("code_fingerprints"), dict)
            or raw["code_fingerprints"].get("research_experiments_v3.py") != plan.get("code_fingerprint")
            or not isinstance(provenance.get("plan_sha256"), str)
            or not _SHA.fullmatch(provenance["plan_sha256"])
            or provenance["plan_sha256"] != plan_sha256):
        checks["data_quality"] = _check("fail", "Permission, source fingerprints and frozen-plan provenance must agree.")
    else:
        checks["data_quality"] = _check("caution", "Source bytes and scoped-row fingerprints agree; upstream rights and issuer-event completeness are unverified.")
    windows = plan.get("windows") if isinstance(plan.get("windows"), dict) else {}
    usage_raw = raw.get("resource_use")
    usage = usage_raw if isinstance(usage_raw, dict) else {}
    if (windows.get("estimation") != ["2018-01-01", "2021-12-31"]
            or windows.get("diagnostic") != ["2023-01-01", "2023-12-31"]
            or windows.get("independent_oos_evidence") is not False
            or usage.get("independent_oos_evidence") is True):
        checks["sample_independence"] = _check("fail", "Only frozen V2 training and retrospective 2023 diagnostic windows are allowed.")
    else:
        checks["sample_independence"] = _check("caution", "2023 is reused retrospective evidence, not independent OOS.")
    budget = plan.get("resource_budget") if isinstance(plan.get("resource_budget"), dict) else {}
    max_seconds = budget.get("max_seconds")
    if (plan.get("parameter_search") is not False or not isinstance(usage_raw, dict)
            or type(budget.get("max_trials")) is not int or budget["max_trials"] < 1
            or type(budget.get("max_input_bars")) is not int or budget["max_input_bars"] < 1
            or not isinstance(max_seconds, (int, float)) or isinstance(max_seconds, bool)
            or not math.isfinite(max_seconds) or max_seconds < 0
            or type(usage.get("trials")) is not int or usage["trials"] != budget["max_trials"]
            or type(usage.get("input_bars")) is not int or not 0 <= usage["input_bars"] <= budget["max_input_bars"]
            or not isinstance(usage.get("elapsed_seconds"), (int, float))
            or isinstance(usage.get("elapsed_seconds"), bool) or not math.isfinite(usage["elapsed_seconds"])
            or not 0 <= usage["elapsed_seconds"] <= max_seconds):
        checks["multiplicity_resources"] = _check("fail", "Execution exceeded or departed from the frozen trial/resource budget.")
    else:
        checks["multiplicity_resources"] = _check("pass", "Only the finite preregistered method/trial budget was used; no search loop.")
    result = raw.get("result")
    if plan.get("experiment_type") == "robustness_falsification":
        if not isinstance(result, dict) or set(result) != {"sh.510300", "sh.510500"}:
            checks["hypothesis_alignment"] = _check("fail", "Both frozen-symbol event-overlap results are required.")
            checks["sample_power"] = _check("fail", "Per-symbol event counts are missing.")
            checks["overlap_dependence"] = _check("fail", "Dependence evidence is missing.")
            outcome = "not_evaluable"
        else:
            valid = all(type(row) is dict and type(row.get("event_count")) is int and row["event_count"] >= 0
                        and type(row.get("overlapping_interval_pairs")) is int
                        and row["overlapping_interval_pairs"] >= 0
                        and type(row.get("greedy_nonoverlap_count")) is int
                        and 0 <= row["greedy_nonoverlap_count"] <= row["event_count"]
                        for row in result.values())
            if not valid:
                checks["hypothesis_alignment"] = _check("fail", "Malformed event counts do not answer the preregistered overlap question.")
                checks["sample_power"] = _check("fail", "Invalid sample counts.")
                checks["overlap_dependence"] = _check("fail", "Invalid dependence counts.")
                outcome = "not_evaluable"
            else:
                event_n = [row["event_count"] for row in result.values()]
                source_finding = plan.get("source_finding") if isinstance(plan.get("source_finding"), dict) else {}
                group_n = source_finding.get("counts", {})
                prior_low = (isinstance(group_n, dict) and set(group_n) == set(result)
                             and any(not isinstance(group_n[symbol], dict)
                                     or group_n[symbol].get("high", 0) < 3
                                     or group_n[symbol].get("low", 0) < 3 for symbol in result))
                if not all(value >= 3 for value in event_n):
                    checks["sample_power"] = _check("caution", "Too few total events for a stable overlap profile; no regime-effect inference is allowed.")
                    outcome = "evidence_insufficient"
                elif prior_low:
                    checks["sample_power"] = _check("caution", "Overlap audit has enough events for description, but the prior high/low groups remain below the frozen n=3 threshold.")
                    outcome = "evidence_insufficient_for_regime_effect"
                else:
                    checks["sample_power"] = _check("caution", "Counts support only a descriptive dependence audit, not inferential power.")
                    outcome = "descriptive_only"
                expected = ("overlapping_intervals" if any(row["overlapping_interval_pairs"] for row in result.values())
                            else "no_overlapping_intervals")
                if raw.get("dependency") != expected:
                    checks["overlap_dependence"] = _check("fail", "Dependence label does not reproduce the interval counts.")
                    outcome = "not_evaluable"
                else:
                    checks["overlap_dependence"] = _check("caution", "Event-interval dependence was measured; intervals share a dataset and do not create independent market evidence.")
                if not isinstance(raw.get("analysis"), str) or "overlap audit" not in raw["analysis"]:
                    checks["hypothesis_alignment"] = _check("fail", "Output does not implement the frozen event-overlap question.")
                    outcome = "not_evaluable"
                elif not any(row["overlapping_interval_pairs"] for row in result.values()):
                    checks["hypothesis_alignment"] = _check("pass", "The preregistered overlap claim is falsified on this descriptive sample.")
                    if outcome == "descriptive_only":
                        outcome = "hypothesis_refuted_descriptively"
                else:
                    checks["hypothesis_alignment"] = _check("pass", "The method detected overlapping event intervals; this does not validate the original regime hypothesis.")
                    if outcome == "descriptive_only":
                        outcome = "descriptive_support"
    elif plan.get("experiment_type") == "descriptive_condition":
        valid = (isinstance(result, dict) and set(result) == {"sh.510300", "sh.510500"}
                 and all(type(row) is dict and type(row.get("n")) is int and row["n"] >= 0
                         and isinstance(row.get("mean_daily_return"), (int, float))
                         for row in result.values()))
        checks["hypothesis_alignment"] = _check("pass" if valid else "fail", "Both-symbol daily descriptive summaries are checked against the registered output contract.")
        checks["sample_power"] = _check("caution", "Descriptive summaries have no hypothesis-test power; formal power is not estimated.")
        checks["overlap_dependence"] = _check("caution", "Daily returns may remain serially dependent; no inferential standard errors are claimed.")
        outcome = "descriptive_only" if valid else "not_evaluable"
    elif plan.get("experiment_type") == "time_series_prediction_control":
        valid = (isinstance(result, dict) and set(result) == {"sh.510300", "sh.510500"}
                 and all(type(row) is dict and type(row.get("n")) is int and row["n"] >= 0
                         and all(isinstance(row.get(field), (int, float)) and math.isfinite(row[field])
                                 for field in ("model_mae", "control_mae", "directional_accuracy"))
                         and 0 <= row["directional_accuracy"] <= 1 for row in result.values()))
        if valid:
            sufficient = all(row["n"] >= 100 for row in result.values())
            checks["sample_power"] = _check("caution", "The 100-pair floor supports only a retrospective descriptive comparison; no formal power estimate or significance test is performed." if sufficient
                                             else "Fewer than 100 one-step pairs; prediction comparison is insufficient.")
            outcome = ("model_descriptively_lower_mae" if all(row["model_mae"] < row["control_mae"] for row in result.values())
                       else "no_consistent_descriptive_advantage") if sufficient else "evidence_insufficient"
        else:
            checks["sample_power"] = _check("fail", "Prediction-control metrics are missing or malformed.")
            outcome = "not_evaluable"
        checks["hypothesis_alignment"] = _check("pass" if valid else "fail", "Fixed one-step forecast and zero-return control are compared without parameter search.")
        checks["overlap_dependence"] = _check("caution", "Adjacent daily forecast errors can be serially dependent; no significance is inferred.")
    elif plan.get("experiment_type") == "strategy_cost_sensitivity":
        valid = (isinstance(result, dict) and set(result) == {"0", "5", "10"}
                 and all(isinstance(result[bps], dict) and set(result[bps]) == {"sh.510300", "sh.510500"}
                         and all(type(row) is dict and row.get("return_basis") == "price_only"
                                 and all(isinstance(row.get(field), (int, float)) and math.isfinite(row[field])
                                         for field in ("price_return", "benchmark_price_return", "total_cost"))
                                 for row in result[bps].values()) for bps in ("0", "5", "10")))
        checks["hypothesis_alignment"] = _check("pass" if valid else "fail", "Only the predeclared existing strategy and fixed 0/5/10 bps scenarios are compared.")
        checks["sample_power"] = _check("caution", "Backtest outcomes are not inferential evidence; trade counts and unmodeled cash actions limit interpretation.")
        checks["overlap_dependence"] = _check("caution", "Strategy and benchmark share the same retrospective 2023 bars; no independent sample is created.")
        outcome = "cost_sensitivity_descriptive" if valid else "not_evaluable"
    elif plan.get("experiment_type") == "market_state_condition":
        valid = (isinstance(result, dict) and set(result) == {"sh.510300", "sh.510500"}
                 and all(type(row) is dict and set(row) == {"high", "low"}
                         and all(type(group) is dict and type(group.get("n")) is int and group["n"] >= 0
                                 and (group["mean_forward_10_session_close"] is None
                                      or isinstance(group["mean_forward_10_session_close"], (int, float)))
                                 for group in row.values()) for row in result.values()))
        enough = valid and all(group["n"] >= 3 for row in result.values() for group in row.values())
        checks["hypothesis_alignment"] = _check("pass" if valid else "fail", "Volatility groups and their fixed forward-return summaries are schema-checked.")
        checks["sample_power"] = _check("caution", "At least three events per group is only a minimum reporting floor, not an adequate formal power analysis." if enough
                                         else "One or more market-state groups are below the frozen minimum of three events.")
        checks["overlap_dependence"] = _check("caution", "Ten-session event labels can overlap; group observations are not independent.")
        outcome = "descriptive_only" if enough else "evidence_insufficient"
    else:
        checks["hypothesis_alignment"] = _check("fail", "Unknown or unreviewed experiment type.")
        checks["sample_power"] = _check("fail", "No method-specific sample review exists.")
        checks["overlap_dependence"] = _check("fail", "Unknown methods fail closed.")
        outcome = "not_executable"
    prior_hashes = []
    for row in history or []:
        prior_hashes.extend(row.get("data_fingerprints", {}).values()
                            if isinstance(row.get("data_fingerprints"), dict) else [])
    new_source_bytes = bool(fingerprints) and not any(value in prior_hashes for value in fingerprints.values())
    checks["evidence_increment"] = _check("caution", "The same source bytes were analyzed previously; this is not independent evidence." if not new_source_bytes
                                          else "Source fingerprints differ from prior records; new bytes do not establish a new source or independent window.")
    checks["research_path_dependence"] = _check("caution" if history else "pass",
        "This opportunity was selected after prior results on the same dataset; one fixed follow-up does not erase research-path dependence." if history
        else "No prior result records were supplied for this evaluation.")
    checks["statistical_power"] = _check("caution", "Formal statistical power was not estimated: effect size and independent-event assumptions are unresolved; the Critic applies the frozen n=3 reporting floor only.")
    failed = any(check["verdict"] == "fail" for check in checks.values())
    claims = []
    if not failed:
        method = plan.get("experiment_type")
        if method == "robustness_falsification":
            if outcome == "descriptive_support":
                claims = ["The frozen 10-session event intervals overlap in the retrospective sample; this does not support the regime-effect hypothesis."]
            elif outcome == "evidence_insufficient_for_regime_effect":
                details = "; ".join(f"{symbol}: {row['overlapping_interval_pairs']} overlapping pairs"
                                     for symbol, row in result.items())
                claims = [f"The overlap audit recorded {details} in a retrospective sample; descriptive only, not evidence for a regime effect."]
            elif outcome == "hypothesis_refuted_descriptively":
                claims = ["No overlapping event intervals were detected in the frozen sample; only the descriptive overlap claim is refuted."]
        elif method == "descriptive_condition" and outcome == "descriptive_only":
            claims = ["Daily close-to-close returns were summarized descriptively; no inferential or trading claim is established."]
        elif method == "time_series_prediction_control":
            if outcome == "model_descriptively_lower_mae":
                claims = ["The fixed naive forecast had lower MAE than the zero-return control for both symbols in this retrospective sample."]
            elif outcome == "no_consistent_descriptive_advantage":
                claims = ["The fixed naive forecast showed no consistent descriptive MAE advantage across both symbols."]
        elif method == "strategy_cost_sensitivity" and outcome == "cost_sensitivity_descriptive":
            claims = ["The existing strategy was compared at fixed price-only 0/5/10 bps scenarios; results are descriptive and omit unresolved corporate actions."]
        elif method == "market_state_condition" and outcome == "descriptive_only":
            claims = ["Fixed volatility-event groups were summarized descriptively; the n=3 floor is not inferential evidence."]
    return {"status": "reject" if failed else "review_only",
            "conclusion": outcome,
            "checks": checks,
            "a7_risk": {"minimum_sample": "descriptive audit only; primary regime groups still underpowered",
                        "overlapping_events": "explicitly measured, not treated as independent trials",
                        "multiple_testing": "single frozen method; no parameter search",
                        "data_quality": "upstream rights/calendar/corporate-action completeness not established"},
            "a8_attribution": {"attribution": "same-source retrospective method diagnostic",
                               "independent_evidence": False,
                               "required_records": ["frozen plan", "source and projected-row hashes",
                                                    "method fingerprint", "resource use", "Critic checks"]},
            "allowed_claims": claims,
            "prohibited_claims": ["Independent OOS evidence", "Verified tradable edge", "Permission to use new data or trade"]}
