"""Pure validation of the user policy; validation never creates an authorization."""
from __future__ import annotations

from datetime import date, datetime, timezone
import hashlib
import json

FROZEN_HYPOTHESES_RELATIVE_PATH = "history/artifacts/trade_diagnostics/0d26fde836ed85062ee1/hypotheses.json"
FROZEN_HYPOTHESES_FILE_SHA256 = "8a07c26bbda778af87b27554134aaa91fe334434238a1041db74e8e341969dbe"
FROZEN_HYPOTHESES_SHA256 = "ac0694eb01fad7bc74e15247b539795fc11eb65419f46d059e8beb7eaedcf2c2"
SOURCE_RAW_RESULT_SHA256 = "0c1edf7ceef02ff198bcf50fb99f87b5e26098e9e5b8a048409337b0f9cff36f"
BOUND_NAMES = ("structure_failure_exit", "signal_anchored_exit_clock")

POLICY_CONTRACT = {
    "version": 1,
    "budget_unit": "preregistered_hypothesis",
    "budget_rule": {
        "cells_per_hypothesis": 18,
        "cells_definition": "2 symbols x 3 development folds x 3 scenarios, exactly as in the hypothesis evaluation_contract",
        "max_new_hypotheses_per_cycle": 2,
        "new_hypothesis_requires": ["economic mechanism from a stored diagnostic", "preregistration before any run",
                                    "falsification rule fixed before data access"],
        "no_grid_no_retry_no_retune": True,
        "prior_trials_counted": {"frozen_backtests": 504, "reset": False},
    },
    "bound_hypotheses": [{"name": name, "source_raw_result_sha256": SOURCE_RAW_RESULT_SHA256} for name in BOUND_NAMES],
    "auto_actions": ["implement_adapter_and_tests", "run_synthetic_causal_T1_terminal_gap_tests",
                     "run_registered_cells_of_bound_hypotheses", "write_trade_ledger_registry_memory",
                     "propose_next_hypotheses_up_to_cycle_cap"],
    "human_required": ["change_or_relax_any_gate", "use_2022_2023_2024_2025_for_selection",
                       "unseal_or_define_independent_window", "grant_data_consent", "paper_live_or_network_budget"],
    "max_auto_status": "DEVELOPMENT_SUPPORT",
    "stop_conditions": ["numerical_data_contract_or_lookahead_error", "cycle_cap_reached", "no_trade_ledger"],
}


def _encoded(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def _validate_policy_structure(policy):
    if not isinstance(policy, dict):
        raise ValueError("policy must be an object")
    if type(policy.get("confirmed_by_user")) is not bool:
        raise ValueError("confirmed_by_user must be a literal boolean")
    if set(policy) - (POLICY_CONTRACT.keys() | {"confirmed_by_user", "confirmed_at", "note"}):
        raise ValueError("unsupported policy fields")
    _encoded(policy)
    for key, expected in POLICY_CONTRACT.items():
        if key not in policy or _encoded(policy[key]) != _encoded(expected):
            raise ValueError("policy differs from the frozen contract: " + key)


def validate_policy(policy, hypotheses_document):
    """Return independent copies in frozen policy order, even while user confirmation is false."""
    _validate_policy_structure(policy)
    if not isinstance(hypotheses_document, dict):
        raise ValueError("hypotheses document must be an object")
    if hashlib.sha256(_encoded(hypotheses_document).encode()).hexdigest() != FROZEN_HYPOTHESES_SHA256:
        raise ValueError("hypotheses document differs from the full frozen preregistration")
    hypotheses = hypotheses_document.get("hypotheses")
    if (not isinstance(hypotheses, list) or len(hypotheses) != 2
            or any(not isinstance(item, dict) for item in hypotheses)
            or [item.get("name") for item in hypotheses] != list(BOUND_NAMES)
            or any(item.get("source_raw_result_sha256") != SOURCE_RAW_RESULT_SHA256 for item in hypotheses)):
        raise ValueError("hypotheses must match the exact two ordered policy bindings")
    return json.loads(_encoded(hypotheses))


def _day(value):
    try:
        if isinstance(value, str) and date.fromisoformat(value).isoformat() == value:
            return value
    except ValueError:
        pass
    raise ValueError("date must be ISO YYYY-MM-DD")


def check_gates(policy, authorization, consent):
    """Check supplied declarations only; Harness/OS/provider enforcement remains independent."""
    blockers = []
    try:
        _validate_policy_structure(policy)
    except (ValueError, TypeError) as exc:
        blockers.append("invalid_policy: " + str(exc))
    if not isinstance(policy, dict) or policy.get("confirmed_by_user") is not True:
        blockers.append("policy_not_confirmed")
    today = datetime.now(timezone.utc).date().isoformat()
    if not isinstance(authorization, dict) or authorization.get("optimization") is not True:
        blockers.append("global_optimization_not_authorized")
    else:
        if authorization.get("status", "granted") != "granted" or authorization.get("revoked") is True:
            blockers.append("global_authorization_not_effective")
        if "allowed_tasks" in authorization:
            blockers.append("scoped_legacy_authorization_is_not_global")
        try:
            if ("valid_from" in authorization and _day(authorization["valid_from"]) > today
                    or "valid_until" in authorization and _day(authorization["valid_until"]) <= today):
                blockers.append("global_authorization_outside_validity")
        except ValueError:
            blockers.append("invalid_global_authorization_dates")
    performance = False
    if not isinstance(consent, dict):
        blockers.append("data_consent_missing")
    else:
        if (type(consent.get("schema_version")) is not int or consent.get("schema_version") != 1
                or consent.get("status") != "granted" or consent.get("provider") != "baostock"):
            blockers.append("data_consent_not_granted_for_baostock")
        symbols = consent.get("symbols")
        if (not isinstance(symbols, list) or len(symbols) != 2
                or any(not isinstance(symbol, str) for symbol in symbols)
                or set(symbols) != {"sh.510300", "sh.510500"}):
            blockers.append("data_consent_symbol_scope_mismatch")
        if consent.get("local_raw_storage") is not True:
            blockers.append("local_raw_storage_not_permitted")
        if consent.get("derived_historical_use") is not True:
            blockers.append("derived_historical_use_not_permitted")
        if consent.get("redistribution") is not False:
            blockers.append("data_consent_requires_no_redistribution")
        purposes = consent.get("permitted_purposes")
        if (not isinstance(purposes, list) or any(not isinstance(item, str) for item in purposes)
                or len(set(purposes)) != len(purposes) or "local_historical_research" not in purposes
                or not set(purposes) <= {"local_historical_research", "derived_historical_use",
                                             "source_reconciliation", "isolated_x1_review"}):
            blockers.append("local_historical_research_not_permitted")
            purposes = []
        external = consent.get("external_model_processing")
        if type(external) is not bool or external != ("isolated_x1_review" in purposes):
            blockers.append("data_consent_external_processing_mismatch")
        reference = consent.get("license_or_permission_reference")
        if not isinstance(reference, str) or not reference.strip():
            blockers.append("data_permission_reference_missing")
        try:
            start, end = _day(consent.get("data_start")), _day(consent.get("data_end"))
            if start > "2018-01-01" or end < "2021-12-31" or start > end:
                blockers.append("data_consent_does_not_cover_development_window")
            if _day(consent.get("retention_until")) <= today:
                blockers.append("data_consent_retention_expired")
        except ValueError:
            blockers.append("invalid_data_consent_dates")
        if "optimization" in consent and consent["optimization"] is not True:
            blockers.append("data_consent_optimization_denied")
        performance = any(consent.get(purpose) is True and purpose in purposes
                          for purpose in ("derived_historical_use", "source_reconciliation"))
    return {"allowed": not blockers, "blockers": blockers,
            "performance_use_permitted": not blockers and performance}
