"""Single frozen volatility-regime diagnostic using only training and 2023 bars."""
from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
from statistics import mean, median, pstdev

from .data_authorization import read_consent
from .local_etf_research import AUTHORIZATION, load_etfs
from .research_permissions import DEFAULT_CONSENT


def _volatility(rows, index):
    closes = [bar["close"] for bar in rows[index - 10:index]]
    return pstdev(closes[i] / closes[i - 1] - 1 for i in range(1, len(closes)))


def run_frozen_diagnostic(plan: dict, data_root: Path) -> dict:
    if (plan.get("schema_version") != 2 or plan.get("kind") != "volatility_regime_diagnostic"
            or plan.get("parameter_search") is not False
            or plan.get("windows", {}).get("diagnostic") != ["2023-01-01", "2023-12-31"]
            or plan.get("windows", {}).get("threshold_estimation") != ["2018-01-01", "2021-12-31"]
            or plan.get("resource_budget", {}).get("max_trials") != 1):
        raise ValueError("experiment must use an unchanged frozen V2 diagnostic plan")
    consent_raw, consent = read_consent(DEFAULT_CONSENT)
    if sha256(consent_raw).hexdigest() != plan["data_availability"]["consent_sha256"]:
        raise ValueError("consent changed after plan freeze")
    bars, evidence = load_etfs(Path(data_root), consent, json.loads(AUTHORIZATION.read_text()))
    if {s: item["raw_sha256"] for s, item in evidence.items()} != plan["data_availability"]["raw_sha256"]:
        raise ValueError("input files changed after plan freeze")
    grouped, all_high, all_low = {}, [], []
    used = 0
    for symbol, rows in bars.items():
        train = [bar for bar in rows if "2018-01-01" <= bar["date"] <= "2021-12-31"]
        validation = [bar for bar in rows if "2023-01-01" <= bar["date"] <= "2023-12-31"]
        if {"train": len(train), "diagnostic": len(validation)} != plan["data_availability"]["counts"][symbol]:
            raise ValueError("window rows changed after design")
        used += len(train) + len(validation)
        if used > plan["resource_budget"]["max_input_bars"]:
            raise ValueError("predeclared input budget exceeded")
        threshold = median(_volatility(train, i) for i in range(20, len(train)))
        high, low = [], []
        for index in range(20, len(validation) - 10):
            if validation[index]["close"] <= max(bar["close"] for bar in validation[index - 20:index]):
                continue
            forward_close = validation[index + 10]["close"] / validation[index]["close"] - 1
            if _volatility(validation, index) > threshold:
                high.append(forward_close)
                all_high.append(forward_close)
            else:
                low.append(forward_close)
                all_low.append(forward_close)
        grouped[symbol] = {"train_median_prior_volatility": threshold,
                           "high_count": len(high), "low_count": len(low),
                           "high_mean_forward_close": mean(high) if high else None,
                           "low_mean_forward_close": mean(low) if low else None,
                           "high_minus_low": mean(high) - mean(low) if high and low else None,
                           "unconditional_breakout_mean": mean(high + low) if high or low else None}
    enough = all(row["high_count"] >= 3 and row["low_count"] >= 3 for row in grouped.values())
    supported = enough and all(row["high_minus_low"] < 0 for row in grouped.values())
    return {"result": grouped,
            "pooled": {"high_count": len(all_high), "low_count": len(all_low),
                       "high_minus_low": mean(all_high) - mean(all_low) if all_high and all_low else None},
            "evaluation": {"sufficient_group_observations": enough,
                           "fixed_hypothesis_supported_descriptively": supported,
                           "status": "descriptive_support_only" if supported else "inconclusive_or_falsified",
                           "independent_oos_evidence": False,
                           "why": "Only 2023 previously used validation; overlapping event horizons and price-only raw closes."},
            "resource_use": {"input_bars": used, "trials": 1},
            "data_fingerprints": {s: item["raw_sha256"] for s, item in evidence.items()},
            "code_fingerprints": {"research_experiments_v2.py": sha256(Path(__file__).read_bytes()).hexdigest()}}
