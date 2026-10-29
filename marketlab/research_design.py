"""Freeze one authorized diagnostic design before performance-bearing calculations."""
from __future__ import annotations

import hashlib
from pathlib import Path

from .data_authorization import read_consent
from .local_etf_research import AUTHORIZATION, EXPECTED_SHA256, load_etfs
import json


def design(candidate, manager, data_root: Path, *, max_bars=3000):
    if candidate.get("kind") != "volatility_regime_diagnostic":
        raise ValueError("no supported V2 experiment for this candidate")
    verdict = manager.check({"name": candidate["kind"], "payload": candidate["scope"]})
    if not verdict["allowed"]:
        raise ValueError("candidate lacks scoped data permission")
    consent_raw, consent = read_consent(manager.consent_path)
    legacy = json.loads(AUTHORIZATION.read_text())
    bars, evidence = load_etfs(Path(data_root), consent, legacy)
    counts = {}
    for symbol, rows in bars.items():
        train = sum("2018-01-01" <= bar["date"] <= "2021-12-31" for bar in rows)
        validation = sum("2023-01-01" <= bar["date"] <= "2023-12-31" for bar in rows)
        counts[symbol] = {"train": train, "diagnostic": validation}
        if train < 200 or validation < 100 or evidence[symbol]["raw_sha256"] != EXPECTED_SHA256[symbol[-6:]]:
            raise ValueError("insufficient or altered local ETF evidence")
    if sum(sum(window.values()) for window in counts.values()) > max_bars:
        raise ValueError("experiment exceeds predeclared row budget")
    return {"schema_version": 2, "kind": candidate["kind"], "research_direction": candidate["id"],
            "hypothesis": candidate["hypothesis"], "strategy_family": "breakout",
            "data_availability": {"source": "frozen local BaoStock raw ETF CSV", "counts": counts,
                                  "raw_sha256": {s: data["raw_sha256"] for s, data in evidence.items()},
                                  "consent_sha256": hashlib.sha256(consent_raw).hexdigest()},
            "windows": {"threshold_estimation": ["2018-01-01", "2021-12-31"],
                        "diagnostic": ["2023-01-01", "2023-12-31"],
                        "excluded": ["2022-01-01", "2022-12-31"],
                        "revealed_test_forbidden": ["2024-01-01", "2025-12-31"]},
            "baseline_model": "unconditional 10-session forward-close mean across the same 2023 breakouts",
            "variables": {"entry_signal": "close > previous 20 closes", "volatility": "standard deviation of nine returns from previous ten closes; exclude event close",
                          "threshold": "per-ETF median of 2018-2021 10-close historical volatility", "forward_sessions": 10,
                          "groups": "higher than train median versus at/below train median"},
            "metrics": ["group_event_counts", "high_minus_low_10_session_forward_close", "pooled_group_difference"],
            "failure_criteria": "For either ETF fewer than 3 observations in a group, or high-minus-low mean >= 0: hypothesis unsupported/inconclusive; no new generalization claim in any case.",
            "out_of_sample_rule": "No untouched independent test exists; 2023 reused for retrospective diagnosis only, never labelled fresh OOS; no 2024-2025 research performance.",
            "resource_budget": {"max_input_bars": max_bars, "max_trials": 1, "max_seconds": 30,
                                "max_output_bytes": 100000},
            "permission": verdict, "parameter_search": False, "commission_slippage_claim": "No fills or trading P&L evaluated; execution costs excluded from event-close diagnostics.",
            "dividend_policy": "Raw close observations exclude cash distributions; no total-return claim."}
