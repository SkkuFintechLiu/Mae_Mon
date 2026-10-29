"""Allowlisted, deterministic V3 experiment adapters; generated code is never executed."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from statistics import mean, median, pstdev
import time

from .data_authorization import read_consent
from .local_etf_research import AUTHORIZATION, EXPECTED_SHA256, load_etfs
from .research_permissions import DEFAULT_CONSENT, PermissionManager, ROOT

SYMBOLS = ["sh.510300", "sh.510500"]
WINDOWS = [["2018-01-01", "2021-12-31"], ["2023-01-01", "2023-12-31"]]
# Each executor has a fixed method, task purpose, sample floor and trial cap.
EXPERIMENTS = {
    "descriptive_condition": {"task_kind": "validation_regime_diagnosis", "max_trials": 1,
                               "min_diagnostic_bars": 100},
    "time_series_prediction_control": {"task_kind": "validation_regime_diagnosis", "max_trials": 1,
                                        "min_diagnostic_bars": 200},
    "strategy_cost_sensitivity": {"task_kind": "validation_cost_sensitivity", "max_trials": 3,
                                   "min_diagnostic_bars": 100},
    "market_state_condition": {"task_kind": "validation_regime_diagnosis", "max_trials": 1,
                                "min_diagnostic_bars": 100},
    "robustness_falsification": {"task_kind": "validation_regime_diagnosis", "max_trials": 1,
                                  "min_diagnostic_bars": 100},
}


def _project(bars: dict, windows=WINDOWS) -> dict:
    allowed = tuple((start, end) for start, end in windows)
    return {symbol: [bar for bar in rows if any(start <= bar["date"] <= end for start, end in allowed)]
            for symbol, rows in bars.items()}


def _projected_hash(rows: list[dict]) -> str:
    payload = json.dumps(rows, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    return hashlib.sha256(payload).hexdigest()


def design_experiment(candidate: dict, manager, data_root: Path, *, max_bars: int = 3000) -> dict:
    """Preflight, project only permitted windows, then freeze the typed plan before metrics."""
    experiment_type = candidate.get("experiment_type")
    spec = EXPERIMENTS.get(experiment_type)
    if (spec is None or candidate.get("kind") != "research_experiment_v3"
            or candidate.get("task_kind") != spec["task_kind"]
            or candidate.get("scope") != {"symbols": SYMBOLS, "windows": WINDOWS}
            or type(max_bars) is not int or max_bars < 1):
        raise ValueError("unknown or invalid V3 experiment specification/scope")
    decision = manager.check({"name": spec["task_kind"], "payload": candidate["scope"]})
    if not decision.get("allowed"):
        raise ValueError(f"V3 permission denied: {decision.get('reason', 'unknown')}")
    consent_raw, consent = read_consent(manager.consent_path)
    legacy = json.loads(AUTHORIZATION.read_text())
    bars, evidence = load_etfs(Path(data_root), consent, legacy)
    projected = _project(bars)
    counts = {symbol: {"estimation": sum("2018-01-01" <= row["date"] <= "2021-12-31" for row in rows),
                       "diagnostic": sum("2023-01-01" <= row["date"] <= "2023-12-31" for row in rows)}
              for symbol, rows in projected.items()}
    if (set(projected) != set(SYMBOLS)
            or any(evidence[symbol]["raw_sha256"] != EXPECTED_SHA256[symbol[-6:]] for symbol in SYMBOLS)
            or any(counts[symbol]["diagnostic"] < spec["min_diagnostic_bars"] for symbol in SYMBOLS)
            or sum(sum(item.values()) for item in counts.values()) > max_bars):
        raise ValueError("V3 data preflight failed: hash, sample floor or resource budget")
    if experiment_type == "robustness_falsification":
        totals = candidate.get("availability_counts")
        if (not isinstance(totals, dict) or set(totals) != set(SYMBOLS)
                or any(type(totals[symbol]) is not int or totals[symbol] < 3 for symbol in SYMBOLS)):
            raise ValueError("overlap audit lacks minimum previously observed event counts")
    return {
        "schema_version": 3, "plan_status": "frozen", "research_direction": candidate["id"],
        "experiment_type": experiment_type, "task_kind": spec["task_kind"],
        "hypothesis": candidate["hypothesis"], "scope": candidate["scope"],
        "source_finding": candidate.get("source_finding"),
        "literature_context": candidate.get("literature_context", []),
        "parameters": {"breakout_lookback": 20, "forward_sessions": 10,
                       "volatility_lookback": 10, "nonoverlap_rule": "next_event_index > prior_kept_index + forward_sessions",
                       "cost_slippage_bps": [0, 5, 10]},
        "metrics": candidate["hypothesis"]["metrics"],
        "data_availability": {
            "source": "frozen local BaoStock raw ETF CSV",
            "raw_sha256": {symbol: evidence[symbol]["raw_sha256"] for symbol in SYMBOLS},
            "projected_sha256": {symbol: _projected_hash(projected[symbol]) for symbol in SYMBOLS},
            "counts": counts,
            "consent_sha256": hashlib.sha256(consent_raw).hexdigest(),
            "forbidden_windows_projected_out": ["2022-01-01/2022-12-31", "2024-01-01/2025-12-31"],
        },
        "windows": {"estimation": WINDOWS[0], "diagnostic": WINDOWS[1],
                    "independent_oos_evidence": False},
        "resource_budget": {"max_input_bars": max_bars, "max_trials": spec["max_trials"],
                            "max_seconds": 30, "max_output_bytes": 100000},
        "permission": decision,
        "parameter_search": False,
        "code_fingerprint": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
    }


def _returns(rows: list[dict]) -> list[float]:
    return [rows[i]["close"] / rows[i - 1]["close"] - 1 for i in range(1, len(rows))]


def _volatility(rows: list[dict], index: int) -> float:
    returns = [rows[i]["close"] / rows[i - 1]["close"] - 1 for i in range(index - 10, index)]
    return pstdev(returns)


def _events(train: list[dict], validation: list[dict], plan: dict) -> list[dict]:
    thresholds = median(_volatility(train, index) for index in range(20, len(train)))
    lookback, horizon = plan["parameters"]["breakout_lookback"], plan["parameters"]["forward_sessions"]
    events = []
    for index in range(lookback, len(validation) - horizon):
        if validation[index]["close"] > max(row["close"] for row in validation[index - lookback:index]):
            events.append({"index": index, "date": validation[index]["date"],
                           "regime": "high" if _volatility(validation, index) > thresholds else "low"})
    return events


def _descriptive(rows_by_symbol: dict) -> dict:
    result = {}
    for symbol, rows in rows_by_symbol.items():
        values = _returns(rows)
        result[symbol] = {"n": len(values), "mean_daily_return": mean(values) if values else None,
                          "median_daily_return": median(values) if values else None,
                          "sd_daily_return": pstdev(values) if len(values) > 1 else None}
    return {"analysis": "daily close-to-close descriptive statistics", "result": result}


def _prediction(rows_by_symbol: dict) -> dict:
    result = {}
    for symbol, rows in rows_by_symbol.items():
        returns = _returns(rows)
        pairs = list(zip(returns, returns[1:]))
        residual = [actual - forecast for forecast, actual in pairs]
        zero_error = [actual for _, actual in pairs]
        result[symbol] = {
            "n": len(pairs), "model": "previous close-to-close return predicts next return",
            "control": "zero-return forecast", "model_mae": mean(abs(value) for value in residual) if residual else None,
            "control_mae": mean(abs(value) for value in zero_error) if zero_error else None,
            "directional_accuracy": sum((forecast >= 0) == (actual >= 0) for forecast, actual in pairs) / len(pairs) if pairs else None,
            "serial_dependence_unadjusted": True,
        }
    return {"analysis": "fixed one-step naive time-series forecast versus zero control", "result": result}


def _cost_sensitivity(rows_by_symbol: dict) -> dict:
    from .backtest import DEFAULT_CONFIG, run_backtest
    runs = {}
    for bps in (0, 5, 10):
        runs[str(bps)] = {}
        for symbol, rows in rows_by_symbol.items():
            config = {**DEFAULT_CONFIG, "slippage_bps": bps}
            record = run_backtest(rows, config=config, permission={"granted": ["derived_historical_use"]})
            metrics = record["metrics"]
            runs[str(bps)][symbol] = {"return_basis": metrics["return_basis"],
                                      "price_return": metrics["price_return"],
                                      "benchmark_price_return": metrics["benchmark"]["price_return"],
                                      "trade_count": metrics["trade_count"],
                                      "total_cost": metrics["total_cost"],
                                      "total_commission": metrics["total_commission"],
                                      "total_slippage": metrics["total_slippage"]}
    return {"analysis": "fixed existing breakout baseline at preregistered 0/5/10 bps slippage", "result": runs}


def _market_state(train_by_symbol: dict, validation_by_symbol: dict, plan: dict) -> dict:
    result = {}
    for symbol, validation in validation_by_symbol.items():
        events = _events(train_by_symbol[symbol], validation, plan)
        groups = {"high": [], "low": []}
        for event in events:
            index = event["index"]
            groups[event["regime"]].append(validation[index + 10]["close"] / validation[index]["close"] - 1)
        result[symbol] = {name: {"n": len(values), "mean_forward_10_session_close": mean(values) if values else None}
                          for name, values in groups.items()}
    return {"analysis": "fixed train-median volatility groups at breakout events", "result": result}


def _overlap(train_by_symbol: dict, validation_by_symbol: dict, plan: dict) -> dict:
    result = {}
    horizon = plan["parameters"]["forward_sessions"]
    for symbol, validation in validation_by_symbol.items():
        events = _events(train_by_symbol[symbol], validation, plan)
        overlaps = sum(events[j]["index"] <= events[i]["index"] + horizon
                       for i in range(len(events)) for j in range(i + 1, len(events)))
        kept, last = [], None
        for event in events:
            if last is None or event["index"] > last + horizon:
                kept.append(event)
                last = event["index"]
        result[symbol] = {"event_count": len(events), "overlapping_interval_pairs": overlaps,
                          "greedy_nonoverlap_count": len(kept),
                          "overlap_fraction_of_events": (len(events) - len(kept)) / len(events) if events else None,
                          "regime_counts": {name: sum(event["regime"] == name for event in events)
                                            for name in ("high", "low")},
                          "nonoverlap_regime_counts": {name: sum(event["regime"] == name for event in kept)
                                                       for name in ("high", "low")}}
    return {"analysis": "10-session event interval overlap audit; no forward return values computed",
            "result": result, "dependency": "overlapping_intervals" if any(
                row["overlapping_interval_pairs"] for row in result.values()) else "no_overlapping_intervals"}


_HANDLERS = {"descriptive_condition": _descriptive,
             "time_series_prediction_control": _prediction,
             "strategy_cost_sensitivity": _cost_sensitivity,
             "market_state_condition": _market_state,
             "robustness_falsification": _overlap}


def run_frozen_experiment(plan: dict, data_root: Path, manager=None) -> dict:
    """Execute one registered method over only rows materialized from frozen windows."""
    if (not isinstance(plan, dict) or plan.get("schema_version") != 3 or plan.get("plan_status") != "frozen"
            or plan.get("parameter_search") is not False or plan.get("scope") != {"symbols": SYMBOLS, "windows": WINDOWS}
            or plan.get("windows") != {"estimation": WINDOWS[0], "diagnostic": WINDOWS[1],
                                        "independent_oos_evidence": False}):
        raise ValueError("invalid or out-of-scope V3 frozen plan")
    experiment_type = plan.get("experiment_type")
    spec, handler = EXPERIMENTS.get(experiment_type), _HANDLERS.get(experiment_type)
    budget = plan.get("resource_budget")
    if (spec is None or handler is None or plan.get("task_kind") != spec["task_kind"]
            or not isinstance(budget, dict) or budget.get("max_trials") != spec["max_trials"]
            or budget.get("max_input_bars", 0) < 1
            or plan.get("code_fingerprint") != hashlib.sha256(Path(__file__).read_bytes()).hexdigest()):
        raise ValueError("no reviewed handler, unchanged code fingerprint or resource budget for V3 experiment")
    if manager is None:
        manager = PermissionManager(ROOT / "config/research_authorization.autonomous_v2.json", DEFAULT_CONSENT)
    permission = manager.check({"name": plan["task_kind"], "payload": plan["scope"]})
    if not permission.get("allowed") or permission != plan.get("permission"):
        raise ValueError("current permission differs from frozen V3 plan")
    raw_consent, consent = read_consent(manager.consent_path)
    if hashlib.sha256(raw_consent).hexdigest() != plan["data_availability"].get("consent_sha256"):
        raise ValueError("data consent changed after plan freeze")
    legacy = json.loads(AUTHORIZATION.read_text())
    bars, evidence = load_etfs(Path(data_root), consent, legacy)
    projected = _project(bars, plan["scope"]["windows"])
    actual_raw = {symbol: evidence[symbol]["raw_sha256"] for symbol in SYMBOLS}
    actual_projected = {symbol: _projected_hash(projected[symbol]) for symbol in SYMBOLS}
    if (actual_raw != plan["data_availability"].get("raw_sha256")
            or actual_projected != plan["data_availability"].get("projected_sha256")):
        raise ValueError("frozen V3 input fingerprints changed")
    estimation, diagnostic = {}, {}
    for symbol, rows in projected.items():
        estimation[symbol] = [row for row in rows if WINDOWS[0][0] <= row["date"] <= WINDOWS[0][1]]
        diagnostic[symbol] = [row for row in rows if WINDOWS[1][0] <= row["date"] <= WINDOWS[1][1]]
    if any(len(diagnostic[symbol]) < spec["min_diagnostic_bars"] for symbol in SYMBOLS):
        raise ValueError("frozen V3 diagnostic sample floor no longer holds")
    input_bars = sum(len(rows) for rows in projected.values())
    if input_bars > budget["max_input_bars"]:
        raise ValueError("frozen V3 input-bar budget exceeded")
    started = time.monotonic()
    if experiment_type == "robustness_falsification":
        raw = handler(estimation, diagnostic, plan)
    elif experiment_type == "market_state_condition":
        raw = handler(estimation, diagnostic, plan)
    else:
        raw = handler(diagnostic)
    elapsed = time.monotonic() - started
    raw["resource_use"] = {"input_bars": input_bars, "trials": spec["max_trials"], "elapsed_seconds": elapsed}
    raw["data_fingerprints"] = actual_raw
    raw["projected_fingerprints"] = actual_projected
    raw["code_fingerprints"] = {"research_experiments_v3.py": hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}
    if elapsed > budget["max_seconds"]:
        raise ValueError("V3 experiment exceeded frozen wall-time budget")
    if len(json.dumps(raw, ensure_ascii=False, allow_nan=False).encode()) > budget["max_output_bytes"]:
        raise ValueError("V3 experiment exceeded frozen output budget")
    return raw
