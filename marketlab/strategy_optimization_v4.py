"""Finite, local-only V4 strategy optimization over the 2018-2021 development window."""
from __future__ import annotations

import argparse
import csv
from datetime import date
import hashlib
import io
import json
import math
import os
from pathlib import Path
import sqlite3
from statistics import mean, median, pstdev, stdev
import time

from .backtest import DEFAULT_CONFIG, run_backtest
from .data_authorization import check_data_access, read_consent
from .local_etf_research import EXPECTED_SHA256, FIELDS
from .research_memory import ResearchMemory
from .research_orchestrator import Store
from .research_permissions import DEFAULT_CONSENT, PermissionManager, ROOT
from .storage import StorageError, StorageManager, database_path

DEFAULT_DATA = Path("/Users/liuhongchuan/WorkBuddy/Action Price/pa_replay_project/data/ashare")
DEFAULT_STATE = StorageManager().state
DEFAULT_GRANT = ROOT / "config/research_authorization.strategy_optimization_v4.json"
V3_MEMORY = ROOT / "runs/autonomous_research_v3_validation_20261025/memory.sqlite3"
TASK_KIND = "strategy_optimization_v4"
SYMBOLS = ["sh.510300", "sh.510500"]
SCOPE = {"symbols": SYMBOLS, "windows": [["2018-01-01", "2021-12-31"]]}
FOLDS = [("2019", "2019-01-01", "2019-12-31"),
         ("2020", "2020-01-01", "2020-12-31"),
         ("2021", "2021-01-01", "2021-12-31")]
BASE_GRID = {"entry_lookback": [20, 40], "exit_lookback": [10, 20],
             "max_holding_days": [20, 40]}
FAMILIES = {
    "breakout_only": {"trend": [0], "volatility": [None], "max_exposure": 0.95,
                      "max_worst_fold_drawdown": 0.55},
    "trend_confirmed": {"trend": [20, 50], "volatility": [None], "max_exposure": 0.75,
                        "max_worst_fold_drawdown": 0.45},
    "volatility_gated": {"trend": [0], "volatility": [0.20, 0.35], "max_exposure": 0.65,
                          "max_worst_fold_drawdown": 0.40},
    "trend_and_volatility": {"trend": [20, 50], "volatility": [0.20, 0.35], "max_exposure": 0.50,
                              "max_worst_fold_drawdown": 0.35},
}
MAX_CANDIDATES = 72
MAX_BACKTESTS = MAX_CANDIDATES * len(FOLDS) * len(SYMBOLS)
MAX_SECONDS = 1800


def _json_bytes(value) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2,
                       allow_nan=False) + "\n").encode("utf-8")


def _hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _immutable_json(path: Path, value) -> str:
    payload = _json_bytes(value)
    digest = hashlib.sha256(payload).hexdigest()
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        if path.read_bytes() != payload:
            raise ValueError(f"immutable V4 artifact differs: {path}")
        return digest
    temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    with temporary.open("xb") as stream:
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())
    try:
        os.link(temporary, path)
    except FileExistsError:
        if path.read_bytes() != payload:
            raise ValueError(f"concurrent immutable V4 artifact differs: {path}")
    finally:
        temporary.unlink(missing_ok=True)
    return digest


def _control(state: Path) -> str:
    path = state / "control.json"
    if not path.exists():
        return "running"
    value = json.loads(path.read_text(encoding="utf-8"))
    if value.get("state") not in {"running", "paused", "stopped"}:
        raise ValueError("invalid V4 service control state")
    return value["state"]


def _read_strategy_memory(path: Path) -> list[dict]:
    """Read only prior strategy knowledge; never query historical result metrics."""
    path = database_path(path)
    if not path.is_file():
        raise ValueError(f"required prior V3 Strategy Memory missing: {path}")
    db = sqlite3.connect(f"file:{path.resolve()}?mode=ro", uri=True)
    try:
        rows = db.execute("SELECT signature,entry FROM knowledge WHERE category='strategy' "
                          "ORDER BY created_at,rowid").fetchall()
    finally:
        db.close()
    output = []
    for signature, raw in rows:
        entry = json.loads(raw)
        output.append({key: entry.get(key) for key in
                       ("source", "claim", "status", "risk_contract", "evaluation_contract")
                       if key in entry} | {"signature": signature})
    if not output:
        raise ValueError("prior Strategy Memory contains no strategy knowledge")
    return output


def _permission(manager: PermissionManager) -> dict:
    raw = manager.grant_path.read_bytes()
    grant = json.loads(raw)
    raw_consent, consent = read_consent(manager.consent_path)
    if (grant.get("optimization") is not True
            or grant.get("parameters_frozen_before_performance_evaluation") is not True
            or consent.get("optimization") is not True):
        raise ValueError("V4 optimization and pre-performance freeze grants are required")
    decision = manager.check({"name": TASK_KIND, "payload": SCOPE})
    if not decision.get("allowed"):
        raise ValueError(f"V4 permission denied: {decision.get('reason')}")
    if decision["scope"]["windows"] != SCOPE["windows"] or decision["scope"]["symbols"] != SYMBOLS:
        raise ValueError("V4 permission scope differs from the frozen 2018-2021 scope")
    return {"decision": decision, "grant_sha256": hashlib.sha256(raw).hexdigest(),
            "consent_sha256": hashlib.sha256(raw_consent).hexdigest()}


def _candidate_specs() -> list[dict]:
    from itertools import product

    output = []
    baseline_parameters = {"structure": "breakout_only", "entry_lookback": 20,
                          "exit_lookback": 10, "max_holding_days": 20,
                          "trend_lookback": 0, "volatility_lookback": 0,
                          "max_annualized_volatility": None}
    baseline_id = hashlib.sha256(_json_bytes(baseline_parameters)).hexdigest()[:16]
    for structure, family in FAMILIES.items():
        for entry, exit_days, holding, trend, volatility in product(
                BASE_GRID["entry_lookback"], BASE_GRID["exit_lookback"],
                BASE_GRID["max_holding_days"], family["trend"], family["volatility"]):
            parameters = {"structure": structure, "entry_lookback": entry,
                          "exit_lookback": exit_days, "max_holding_days": holding,
                          "trend_lookback": trend, "volatility_lookback": 20 if volatility is not None else 0,
                          "max_annualized_volatility": volatility}
            candidate_id = hashlib.sha256(_json_bytes(parameters)).hexdigest()[:16]
            risk = {"contract": "cash-only gross-exposure ceiling; no leverage or stop-loss claim",
                    "max_exposure_fraction": family["max_exposure"],
                    "reserve_ratio": round(1 - family["max_exposure"], 8)}
            evaluation = {"contract": "forward development-fold, price-only, costs-included multi-objective",
                          "max_worst_fold_drawdown": family["max_worst_fold_drawdown"],
                          "minimum_round_trips_per_symbol": 3,
                          "must_not_underperform_baseline_mean_return": True,
                          "must_not_worsen_baseline_worst_drawdown": True,
                          "must_not_worsen_baseline_neighborhood_sensitivity": True}
            output.append({"candidate_id": candidate_id, "parameters": parameters,
                           "risk_contract": risk, "evaluation_contract": evaluation,
                           "parent_candidate_id": None if structure == "breakout_only" and
                               (entry, exit_days, holding, trend, volatility) == (20, 10, 20, 0, None)
                               else baseline_id,
                           "mutation": [key for key, value in parameters.items()
                                        if value != {
                                            "structure": "breakout_only", "entry_lookback": 20, "exit_lookback": 10,
                                            "max_holding_days": 20, "trend_lookback": 0,
                                            "volatility_lookback": 0,
                                            "max_annualized_volatility": None}[key]],
                           "hypothesis": {
                               "breakout_only": "Existing 20/10/20 breakout control; parameter neighbors test local robustness.",
                               "trend_confirmed": "Breakout entries additionally require a rising two-block moving-average trend.",
                               "volatility_gated": "Breakout entries are gated by trailing realized annualized volatility.",
                               "trend_and_volatility": "Breakout entries require both rising trend and bounded trailing volatility.",
                           }[structure]})
    if len(output) != MAX_CANDIDATES or len({item["candidate_id"] for item in output}) != MAX_CANDIDATES:
        raise AssertionError("V4 finite candidate space must contain exactly 72 unique candidates")
    return output


def freeze_plan(state: Path, manager: PermissionManager, *, memory_path: Path = V3_MEMORY) -> tuple[dict, str]:
    permission = _permission(manager)
    memory = _read_strategy_memory(memory_path)
    candidates = _candidate_specs()
    fingerprints = {"optimizer_sha256": _hash(Path(__file__)),
                    "backtest_sha256": _hash(Path(__file__).with_name("backtest.py")),
                    "source_adapter_sha256": _hash(Path(__file__).with_name("local_etf_research.py"))}
    plan = {
        "schema_version": 4, "plan_status": "frozen_before_market_performance",
        "task_kind": TASK_KIND, "scope": SCOPE,
        "windows": {"development": ["2018-01-01", "2021-12-31"],
                    "validation_folds": [[start, end] for _, start, end in FOLDS],
                    "independent_oos_evidence": False,
                    "excluded": ["2022-01-01/2022-12-31", "2023-01-01/2023-12-31",
                                 "2024-01-01/2025-12-31"]},
        "source": "Existing local raw BaoStock ETF daily CSV; after a whole-file digest check, convert/measure OHLCV values only for 2018-2021.",
        "data_sha256": dict(EXPECTED_SHA256),
        "prior_strategy_memory": memory, "candidates": candidates,
        "search": {"base_grid": BASE_GRID, "structures": FAMILIES,
                   "candidate_count": MAX_CANDIDATES, "backtest_cap": MAX_BACKTESTS,
                   "filters": "Rising mean: current trailing p-session close mean > preceding p-session close mean. "
                              "Volatility: population SD of trailing 20 close-to-close returns * sqrt(252).",
                   "fold_protocol": "For each validation year 2019, 2020, 2021, pass only bars through that year; "
                                   "use prior available bars as indicator warm-up, keep account idle before Jan 1, "
                                   "and reset cash independently for each symbol-year cell.",
                   "costs": {key: DEFAULT_CONFIG[key] for key in
                            ("commission_rate", "min_commission", "slippage_bps", "lot_size")}},
        "selection": {"eligibility": "Family A8 drawdown ceiling and >=3 round trips per ETF; versus baseline, "
                                      "mean fold return, worst-fold drawdown, and neighbor sensitivity may not worsen; "
                                      "at least two among mean return, worst drawdown, neighbor sensitivity, cost, and "
                                      "turnover must strictly improve.",
                       "pareto_objectives": ["mean_fold_return:max", "median_fold_sharpe:max",
                                             "worst_fold_drawdown:min", "fold_return_dispersion:min",
                                             "neighbor_sensitivity:min", "total_cost:min", "turnover:min",
                                             "complexity:min"],
                       "tie_break": "On eligible Pareto-front candidates, sum ordinal ranks over the listed objectives; "
                                    "then lower complexity, lower cost, lower turnover, candidate_id. No single Sharpe winner."},
        "resource_budget": {"max_candidates": MAX_CANDIDATES, "max_backtests": MAX_BACKTESTS,
                            "max_input_bars_per_symbol": 1200, "max_seconds": MAX_SECONDS},
        "permission": permission["decision"], "grant_sha256": permission["grant_sha256"],
        "consent_sha256": permission["consent_sha256"], "code_fingerprints": fingerprints,
    }
    _immutable_json(state / "authorization.json", json.loads(manager.grant_path.read_bytes()))
    _immutable_json(state / "data_access_consent.json", json.loads(manager.consent_path.read_bytes()))
    path = state / "plan.json"
    plan_hash = _immutable_json(path, plan)
    return plan, plan_hash


def _load_development_data(data_root: Path, manager: PermissionManager, plan: dict) -> tuple[dict, dict]:
    """Verify frozen files, but convert OHLCV values only inside 2018-2021."""
    if plan["scope"] != SCOPE or plan["data_sha256"] != EXPECTED_SHA256:
        raise ValueError("invalid V4 scope or raw-file fingerprints")
    _, consent = read_consent(manager.consent_path)
    bars_by_symbol, evidence = {}, {}
    for symbol in SYMBOLS:
        code = symbol[-6:]
        check_data_access(consent, "baostock", symbol, "2018-01-01", "2021-12-31")
        path = data_root / "daily" / "raw" / f"{code}.csv"
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"missing or symlinked raw ETF file: {code}")
        raw = path.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        if digest != EXPECTED_SHA256[code]:
            raise ValueError(f"raw ETF SHA256 changed: {code}")
        reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))
        if reader.fieldnames is None or not FIELDS <= set(reader.fieldnames):
            raise ValueError(f"missing ETF columns: {code}")
        bars, previous = [], ""
        for row in reader:
            day = row["date"]
            if not "2018-01-01" <= day <= "2021-12-31":
                continue
            if (row["symbol"] != code or row["group"] != "etf" or row["market"] != "SH"
                    or date.fromisoformat(day).isoformat() != day or day <= previous):
                raise ValueError(f"invalid development-window ETF date/symbol: {code} {day}")
            previous = day
            if row["tradestatus"] not in ("0", "1"):
                raise ValueError(f"invalid ETF trade status: {code} {day}")
            if row["tradestatus"] == "0":
                continue
            values = {key: float(row[key]) for key in ("open", "high", "low", "close", "volume")}
            if (not all(math.isfinite(value) for value in values.values())
                    or min(values[key] for key in ("open", "high", "low", "close")) <= 0
                    or values["volume"] <= 0
                    or values["low"] > min(values["open"], values["close"])
                    or values["high"] < max(values["open"], values["close"])):
                raise ValueError(f"invalid tradable ETF OHLCV: {code} {day}")
            bars.append({"date": day, "symbol": symbol, **values})
        if not 500 <= len(bars) <= 1200:
            raise ValueError(f"unexpected development-window row count for {code}: {len(bars)}")
        bars_by_symbol[symbol] = bars
        evidence[symbol] = {"raw_sha256": digest, "parsed_window": ["2018-01-01", "2021-12-31"],
                            "rows": len(bars), "first": bars[0]["date"], "last": bars[-1]["date"],
                            "basis": "local raw price; price_only; no total-return claim"}
    return bars_by_symbol, evidence


def _sharpe(values: list[float]) -> float | None:
    returns = [current / previous - 1 for previous, current in zip(values, values[1:])]
    if len(returns) < 2:
        return None
    deviation = stdev(returns)
    return math.sqrt(252) * mean(returns) / deviation if deviation else None


def _measure_fold(bars: list[dict], start: str, end: str, config: dict,
                  filters: dict, symbol: str, *, entry_signals=None, keep_trades=False, engine=None) -> dict:
    through_end = [bar for bar in bars if bar["date"] <= end]
    extra = {"entry_signals": entry_signals} if entry_signals is not None else {}
    run = (engine or run_backtest)(through_end, config, symbol=symbol,
                                  entry_filters=filters, evaluation_start=start, **extra)
    equity = [point for point in run["equity"] if start <= point["date"] <= end]
    if len(equity) < 3 or not equity[0]["date"] >= start:
        raise ValueError(f"insufficient fold equity: {symbol} {start}")
    values = [point["equity"] for point in equity]
    peak, drawdown = DEFAULT_CONFIG["initial_cash"], 0.0
    for value in values:
        peak = max(peak, value)
        drawdown = max(drawdown, 1 - value / peak)
    trades = run["trades"]
    gross = sum(trade["quantity"] * (trade["entry_reference_price"] + trade["exit_reference_price"])
                for trade in trades)
    metrics = run["metrics"]
    return {**({"trades": trades} if keep_trades else {}),
            "symbol": symbol, "fold": start[:4], "validation_window": [start, end],
            "price_return": values[-1] / DEFAULT_CONFIG["initial_cash"] - 1,
            "max_drawdown": drawdown, "sharpe": _sharpe(values),
            "round_trips": len(trades), "total_cost": metrics["total_cost"],
            "total_commission": metrics["total_commission"], "total_slippage": metrics["total_slippage"],
            "gross_turnover": gross / DEFAULT_CONFIG["initial_cash"],
            "benchmark_price_return": metrics["benchmark"]["price_return"],
            "return_basis": "price_only", "equity_observations": len(values)}


def _summarize(candidate: dict, bars_by_symbol: dict, *, engine=None) -> dict:
    p = candidate["parameters"]
    config = {**DEFAULT_CONFIG, "entry_lookback": p["entry_lookback"],
              "exit_lookback": p["exit_lookback"], "max_holding_days": p["max_holding_days"],
              "reserve_ratio": candidate["risk_contract"]["reserve_ratio"]}
    filters = {"trend_lookback": p["trend_lookback"],
               "volatility_lookback": p["volatility_lookback"],
               "max_annualized_volatility": p["max_annualized_volatility"]}
    folds = [_measure_fold(bars_by_symbol[symbol], start, end, config, filters, symbol, engine=engine)
             for symbol in SYMBOLS for _, start, end in FOLDS]
    returns = [item["price_return"] for item in folds]
    sharpes = [item["sharpe"] for item in folds if item["sharpe"] is not None]
    return {"candidate_id": candidate["candidate_id"], "parameters": p,
            "risk_contract": candidate["risk_contract"],
            "evaluation_contract": candidate["evaluation_contract"],
            "parent_candidate_id": candidate["parent_candidate_id"], "mutation": candidate["mutation"],
            "hypothesis": candidate["hypothesis"], "folds": folds,
            "mean_fold_return": mean(returns), "median_fold_return": median(returns),
            "median_fold_sharpe": median(sharpes) if sharpes else None,
            "worst_fold_drawdown": max(item["max_drawdown"] for item in folds),
            "fold_return_dispersion": pstdev(returns),
            "total_cost": sum(item["total_cost"] for item in folds),
            "total_commission": sum(item["total_commission"] for item in folds),
            "total_slippage": sum(item["total_slippage"] for item in folds),
            "turnover": sum(item["gross_turnover"] for item in folds) / len(folds),
            "round_trips": sum(item["round_trips"] for item in folds),
            "round_trips_by_symbol": {symbol: sum(item["round_trips"] for item in folds
                                                   if item["symbol"] == symbol) for symbol in SYMBOLS},
            "complexity": int(p["trend_lookback"] > 0) + int(p["max_annualized_volatility"] is not None)}


def _neighborhood_sensitivity(candidates: list[dict]) -> None:
    dimensions = ("entry_lookback", "exit_lookback", "max_holding_days", "trend_lookback",
                  "volatility_lookback", "max_annualized_volatility")
    for candidate in candidates:
        neighbors = []
        for other in candidates:
            if other is candidate or other["parameters"]["structure"] != candidate["parameters"]["structure"]:
                continue
            if sum(candidate["parameters"][key] != other["parameters"][key] for key in dimensions) == 1:
                neighbors.append(abs(candidate["mean_fold_return"] - other["mean_fold_return"]))
        candidate["neighbor_sensitivity"] = max(neighbors) if neighbors else 0.0
        candidate["neighbor_count"] = len(neighbors)


def _objectives(candidate: dict) -> tuple:
    return (candidate["mean_fold_return"],
            candidate["median_fold_sharpe"] if candidate["median_fold_sharpe"] is not None else -1e100,
            -candidate["worst_fold_drawdown"], -candidate["fold_return_dispersion"],
            -candidate["neighbor_sensitivity"], -candidate["total_cost"],
            -candidate["turnover"], -candidate["complexity"])


def _pareto_front(candidates: list[dict]) -> set[str]:
    front = set()
    for candidate in candidates:
        objective = _objectives(candidate)
        if not any(all(a >= b for a, b in zip(_objectives(other), objective))
                   and any(a > b for a, b in zip(_objectives(other), objective))
                   for other in candidates if other is not candidate):
            front.add(candidate["candidate_id"])
    return front


def _eligible(candidate: dict, baseline: dict) -> tuple[bool, list[str]]:
    reasons = []
    contract = candidate["evaluation_contract"]
    if candidate["worst_fold_drawdown"] > contract["max_worst_fold_drawdown"]:
        reasons.append("A8 family worst-fold drawdown ceiling exceeded")
    if any(candidate["round_trips_by_symbol"][symbol] < contract["minimum_round_trips_per_symbol"]
           for symbol in SYMBOLS):
        reasons.append("A8 minimum three round trips per ETF not met")
    if candidate["mean_fold_return"] < baseline["mean_fold_return"]:
        reasons.append("mean development-fold return below baseline")
    if candidate["worst_fold_drawdown"] > baseline["worst_fold_drawdown"]:
        reasons.append("worst-fold drawdown worse than baseline")
    if candidate["neighbor_sensitivity"] > baseline["neighbor_sensitivity"] + 1e-12:
        reasons.append("parameter-neighborhood sensitivity worse than baseline")
    checks = [candidate["mean_fold_return"] > baseline["mean_fold_return"] + 1e-12,
              candidate["worst_fold_drawdown"] < baseline["worst_fold_drawdown"] - 1e-12,
              candidate["neighbor_sensitivity"] < baseline["neighbor_sensitivity"] - 1e-12,
              candidate["total_cost"] < baseline["total_cost"] - 1e-9,
              candidate["turnover"] < baseline["turnover"] - 1e-12]
    if sum(checks) < 2:
        reasons.append("fewer than two predeclared objective improvements over baseline")
    return not reasons, reasons


def _rank_eligible(candidates: list[dict]) -> dict[str, int]:
    fields = (("mean_fold_return", True), ("median_fold_sharpe", True),
              ("worst_fold_drawdown", False), ("fold_return_dispersion", False),
              ("neighbor_sensitivity", False), ("total_cost", False),
              ("turnover", False), ("complexity", False))
    scores = {candidate["candidate_id"]: 0 for candidate in candidates}
    for key, higher in fields:
        ordered = sorted(candidates, key=lambda item: (
            -(item[key] if item[key] is not None else -1e100) if higher else
            (item[key] if item[key] is not None else 1e100), item["candidate_id"]))
        for rank, candidate in enumerate(ordered):
            scores[candidate["candidate_id"]] += rank
    return scores


def run_search(plan: dict, bars_by_symbol: dict) -> dict:
    if (plan.get("schema_version") != 4 or plan.get("plan_status") != "frozen_before_market_performance"
            or plan.get("scope") != SCOPE
            or plan.get("search", {}).get("base_grid") != BASE_GRID
            or plan.get("search", {}).get("structures") != FAMILIES
            or plan.get("search", {}).get("candidate_count") != MAX_CANDIDATES
            or plan.get("search", {}).get("backtest_cap") != MAX_BACKTESTS
            or plan.get("resource_budget", {}).get("max_seconds") != MAX_SECONDS):
        raise ValueError("invalid or out-of-scope frozen V4 plan")
    if set(bars_by_symbol) != set(SYMBOLS):
        raise ValueError("both authorized V4 symbols are required")
    specs = _candidate_specs()
    if plan.get("candidates") != specs:
        raise ValueError("candidate list differs from frozen V4 search specification")
    started = time.monotonic()
    results = []
    for candidate in specs:
        if time.monotonic() - started > MAX_SECONDS:
            raise ValueError("V4 search exceeded its frozen 1800-second budget")
        results.append(_summarize(candidate, bars_by_symbol))
    baseline = next(item for item in results if item["candidate_id"] == next(
        spec["candidate_id"] for spec in specs if spec["parent_candidate_id"] is None))
    _neighborhood_sensitivity(results)
    pareto = _pareto_front(results)
    eligible = []
    for candidate in results:
        if candidate is baseline:
            candidate["acceptance"] = "baseline_reference"
            candidate["failure_reasons"] = []
            continue
        passes, reasons = _eligible(candidate, baseline)
        if passes and candidate["candidate_id"] not in pareto:
            reasons.append("dominated on the predeclared multi-objective Pareto frontier")
            passes = False
        candidate["failure_reasons"] = reasons
        candidate["acceptance"] = "eligible" if passes else "rejected"
        if passes:
            eligible.append(candidate)
    ranks = _rank_eligible(eligible) if eligible else {}
    if eligible:
        selected = min(eligible, key=lambda item: (ranks[item["candidate_id"]], item["complexity"],
                                                   item["total_cost"], item["turnover"], item["candidate_id"]))
        selection_reason = "Selected from eligible Pareto front by predeclared summed ordinal ranks across eight objectives."
    else:
        selected = baseline
        selection_reason = "No non-baseline candidate passed the predeclared A7/A8 and baseline-relative gates; retained baseline."
    for candidate in results:
        candidate["pareto_front"] = candidate["candidate_id"] in pareto
        candidate["selection_rank_sum"] = ranks.get(candidate["candidate_id"])
        candidate["selected"] = candidate["candidate_id"] == selected["candidate_id"]
    return {"plan_status": "executed_frozen_search", "scope": SCOPE,
            "evaluation_window_type": "forward validation inside development period; not independent OOS",
            "return_basis": "price_only", "symbols": SYMBOLS, "folds": [[start, end] for _, start, end in FOLDS],
            "candidate_count": len(results), "backtest_count": len(results) * len(SYMBOLS) * len(FOLDS),
            "baseline_candidate_id": baseline["candidate_id"],
            "selected_candidate_id": selected["candidate_id"],
            "selection_reason": selection_reason,
            "director": {"budget_spent_candidates": len(results), "budget_limit_candidates": MAX_CANDIDATES,
                         "next_action": "stop_budget_exhausted_no_new_window_authorized",
                         "research_direction": "No additional optimization round scheduled; retain the frozen result until a new development budget/window is authorized."},
            "pareto_front_candidate_ids": sorted(pareto), "eligible_candidate_ids": sorted(item["candidate_id"] for item in eligible),
            "baseline": baseline, "selected": selected, "candidates": results,
            "limitations": ["Validation folds are all inside the 2018-2021 development window and are not independent OOS evidence.",
                            "Raw unadjusted ETF prices produce price-only returns; distributions and corporate-action total returns are not included.",
                            "Full-file bytes were SHA-256 checked and CSV-decoded, but 2022, 2023, and 2024-2025 OHLCV cells were not converted to numbers or used to calculate metrics.",
                            "510500 adjustment method, BaoStock upstream rights, complete exchange calendar, and actual fills remain unverified.",
                            "No paper trading, live trading, or external data acquisition was performed."]}


def _execute(state: Path, data_root: Path, manager: PermissionManager, memory: ResearchMemory,
             payload: dict, checkpoint: dict | None) -> dict:
    plan_path = state / "plan.json"
    plan_raw = plan_path.read_bytes()
    plan_hash = hashlib.sha256(plan_raw).hexdigest()
    if plan_hash != payload.get("plan_sha256"):
        raise ValueError("V4 plan changed after task submission")
    plan = json.loads(plan_raw)
    permission = _permission(manager)
    if permission["decision"] != plan["permission"] or permission["grant_sha256"] != plan["grant_sha256"]:
        raise ValueError("V4 permission changed after the plan freeze")
    if {"optimizer_sha256": _hash(Path(__file__)),
        "backtest_sha256": _hash(Path(__file__).with_name("backtest.py")),
        "source_adapter_sha256": _hash(Path(__file__).with_name("local_etf_research.py"))} != plan["code_fingerprints"]:
        raise ValueError("V4 code changed after the plan freeze")
    bars, evidence = _load_development_data(data_root, manager, plan)
    result = run_search(plan, bars)
    result["plan_sha256"] = plan_hash
    result["authorization"] = permission["decision"]
    result["data_evidence"] = evidence
    result["code_fingerprints"] = plan["code_fingerprints"]
    output_dir = state / "experiments" / plan_hash[:16]
    raw_hash = _immutable_json(output_dir / "raw_result.json", result)
    data_fingerprints = {symbol: value["raw_sha256"] for symbol, value in evidence.items()}
    for candidate in result["candidates"]:
        task_id = f"{plan_hash[:16]}:{candidate['candidate_id']}"
        memory_record = {
            "data_version": "local-baostock-development-only-2018-2021-v4",
            "source": plan["source"], "hypothesis": candidate["hypothesis"],
            "design": {"plan_sha256": plan_hash, "candidate_id": candidate["candidate_id"],
                       "parent_candidate_id": candidate["parent_candidate_id"],
                       "risk_contract": candidate["risk_contract"],
                       "evaluation_contract": candidate["evaluation_contract"]},
            "parameters": candidate["parameters"], "result": candidate,
            "independent_evaluation": {"status": candidate["acceptance"],
                                        "pareto_front": candidate["pareto_front"],
                                        "selection_rank_sum": candidate["selection_rank_sum"]},
            "failure_reason": "; ".join(candidate["failure_reasons"]) or None,
            "recommendations": ["do_not_select_on_2023_or_2024_2025",
                                "no_independent_oos_claim_from_development_folds"],
            "code_fingerprints": plan["code_fingerprints"],
            "data_fingerprints": data_fingerprints,
            "permission": permission["decision"],
            "plan_sha256": plan_hash, "raw_result_sha256": raw_hash,
        }
        memory.save(task_id, TASK_KIND, memory_record)
        memory.remember("experience", task_id, {
            "source": str(output_dir / "raw_result.json"),
            "claim": candidate["hypothesis"], "status": candidate["acceptance"],
            "reason": candidate["failure_reasons"], "candidate_id": candidate["candidate_id"]})
        memory.remember("strategy", task_id, {
            "source": str(output_dir / "raw_result.json"), "claim": candidate["hypothesis"],
            "status": candidate["acceptance"], "risk_contract": candidate["risk_contract"],
            "evaluation_contract": candidate["evaluation_contract"]})
    return {"plan_sha256": plan_hash, "raw_result_sha256": raw_hash,
            "raw_result": str(output_dir / "raw_result.json"),
            "candidate_count": result["candidate_count"],
            "selected_candidate_id": result["selected_candidate_id"],
            "selection_reason": result["selection_reason"],
            "next_action": result["director"]["next_action"]}


def _validate_state_path(state: Path, data_root: Path = DEFAULT_DATA) -> Path:
    try:
        resolved = database_path(Path(state) / "queue.sqlite3").parent
    except StorageError as exc:
        raise ValueError(str(exc)) from exc
    data_resolved = Path(data_root).resolve()
    runs_root = (ROOT / "runs").resolve()
    persistent = resolved == StorageManager().state
    if not persistent and (resolved.parent != runs_root
            or not resolved.name.startswith("autonomous_strategy_optimization_v4_")):
        raise ValueError("V4 state must be a dedicated V4 directory directly under project runs/")
    if resolved == data_resolved or resolved in data_resolved.parents or data_resolved in resolved.parents:
        raise ValueError("V4 state and raw data directories must be separate")
    allowed = {"plan.json", "authorization.json", "data_access_consent.json", "queue.sqlite3",
               "memory.sqlite3", "control.json", "experiments", "queue.sqlite3-wal",
               "queue.sqlite3-shm", "memory.sqlite3-wal", "memory.sqlite3-shm"}
    if resolved.exists():
        entries = list(resolved.iterdir())
        if any(item.name not in allowed or item.is_symlink() for item in entries):
            raise ValueError("refusing to write into a pre-existing non-V4 run directory")
        if any(item.is_file() and item.stat().st_nlink > 1 for item in entries):
            raise ValueError("V4 state files must not be hard-linked to another run")
        experiments = resolved / "experiments"
        if experiments.exists() and (not experiments.is_dir()
                                     or any(item.is_symlink() for item in experiments.rglob("*"))):
            raise ValueError("V4 experiment artifacts must not contain symlinks")
    return resolved


def tick(state: Path = DEFAULT_STATE, data_root: Path = DEFAULT_DATA, *,
         manager: PermissionManager | None = None, memory_path: Path = V3_MEMORY) -> dict:
    state, data_root, memory_path = Path(state), Path(data_root), Path(memory_path)
    state = _validate_state_path(state, data_root)
    # Recovery never turns an absent run directory into a fresh research budget.
    canonical = StorageManager()
    canonical.verify()
    saved_plan = canonical.state / "plan.json"
    if saved_plan.is_file():
        plan_hash = _hash(saved_plan)
        result_path = canonical.state / "experiments" / plan_hash[:16] / "raw_result.json"
        if not result_path.is_file():
            raise ValueError("historical V4 result missing; recover evidence before executing")
        result = json.loads(result_path.read_bytes())
        if result.get("plan_sha256") != plan_hash or result.get("candidate_count") != MAX_CANDIDATES:
            raise ValueError("historical V4 result binding is invalid")
        store = Store(canonical.queue_path)
        previous = next((t for t in store.list_tasks() if t["name"] == TASK_KIND
                         and t["payload"].get("plan_sha256") == plan_hash), None)
        if previous is None:
            raise ValueError("historical V4 task missing; recover it without resetting budget")
        return {"status": "EXHAUSTED_RESEARCH_BUDGET", "run": previous,
                "plan_sha256": plan_hash, "new_search_performed": False,
                "budget_spent_candidates": result["candidate_count"],
                "budget_spent_backtests": result["backtest_count"],
                "next_action": "python3 -B -m marketlab.research_recovery reproduce"}
    raise ValueError("V4 historical state unavailable; explicit recovery required before execution")


def _start_authorized_search(state, data_root, manager, memory_path):
    """Legacy implementation retained for review, not a public budget-reset entry."""
    manager = manager or PermissionManager(DEFAULT_GRANT, DEFAULT_CONSENT)
    store = Store(state / "queue.sqlite3")
    memory = ResearchMemory(state / "memory.sqlite3")
    prior = _read_strategy_memory(memory_path)
    for item in prior:
        signature = "prior-v3:" + item["signature"]
        memory.remember("strategy", signature, {
            "source": str(memory_path), "claim": item.get("claim", ""),
            "status": item.get("status", "historical_strategy_knowledge"),
            "risk_contract": item.get("risk_contract"),
            "evaluation_contract": item.get("evaluation_contract")})
    plan, plan_hash = freeze_plan(state, manager, memory_path=memory_path)
    task = store.create(TASK_KIND, {"plan_sha256": plan_hash}, key="v4:" + plan_hash,
                        max_attempts=2)
    control = _control(state)
    if control != "running":
        outcome = {"id": task["id"], "status": control, "result": None, "error": None}
    else:
        def permission_gate(selected):
            current = _permission(manager)
            return current["decision"] == plan["permission"]
        outcome = store.run_one({TASK_KIND: lambda _kind, payload, checkpoint:
                                 _execute(state, data_root, manager, memory, payload, checkpoint)},
                                permission_callback=permission_gate, worker="v4-local", lease_seconds=3600)
        if outcome is None:
            saved = store.get(task["id"])
            outcome = {"id": task["id"], "status": saved["status"],
                       "result": saved["result"], "error": saved["error"]}
    return {"status": outcome["status"], "run": outcome,
            "tasks": store.list_tasks(), "events": store.events(),
            "memory_research_count": len(memory.history()),
            "memory_knowledge_count": len(memory.recall()),
            "plan_sha256": plan_hash}


def _pilot_summary(cells):
    folds = [cell["metrics"] for cell in cells]
    return {"mean_fold_return": mean(f["price_return"] for f in folds),
            "worst_fold_drawdown": max(f["max_drawdown"] for f in folds),
            "total_cost": sum(f["total_cost"] for f in folds),
            "turnover": mean(f["gross_turnover"] for f in folds),
            "round_trips": sum(f["round_trips"] for f in folds),
            "minimum_fold_round_trips": min(f["round_trips"] for f in folds),
            "round_trips_by_symbol": {symbol: sum(f["round_trips"] for f in folds if f["symbol"] == symbol)
                                      for symbol in SYMBOLS},
            "folds": folds, "nonoverlapping_position_episodes": sum(len(c["trades"]) for c in cells),
            "independent_observations": None}


def run_mechanism_pilot(proposal_path: Path, data_root: Path = DEFAULT_DATA):
    """Execute the explicitly approved finite mechanism pilot through the existing engine/queue."""
    from contextlib import closing
    import importlib.util
    from .research_mechanisms import signals, verify_causality
    from .research_permissions import AuthorizationLedger
    from .storage import connect_database
    from .strategy_registry import StrategyRegistry

    storage = StorageManager()
    proposal_path = Path(proposal_path).resolve()
    protocol_hash = _hash(proposal_path)
    proposal = json.loads(proposal_path.read_bytes())
    authorization_id = "mechanism-pilot-4453584d086f5f27-approved-20261025"
    if protocol_hash != "4453584d086f5f27de7289249a030763c013462c0f95e3a66ca55ae399e384d4":
        raise ValueError("only the single explicitly approved mechanism protocol may execute")
    ledger = AuthorizationLedger(storage.queue_path, require_existing=True)
    request = {"authorization_id": authorization_id, "project": str(ROOT), "source": "baostock",
               "operation": "mechanism_development_pilot", "purpose": "derived_historical_use",
               "paths": [str(storage.root), str(Path(data_root).resolve()), str(proposal_path)], "scope": SCOPE}
    if not ledger.check(request)["allowed"]:
        raise ValueError("the new bounded mechanism grant is unavailable, expired or revoked")
    registry, store = StrategyRegistry(storage.queue_path), Store(storage.queue_path)
    candidates = [s for s in registry.list() if s["provenance"].get("plan_sha256") == protocol_hash]
    if len(candidates) != 3 or {s["parameters"]["structure"] for s in candidates} != {c["name"] for c in proposal["candidates"]}:
        raise ValueError("the three approved registered mechanisms are incomplete")
    baseline_id = proposal["parent_strategy_id"]
    baseline = registry.get(baseline_id)
    fingerprints = {"optimizer_sha256": _hash(Path(__file__)),
                    "backtest_sha256": _hash(Path(__file__).with_name("backtest.py")),
                    "mechanism_sha256": _hash(Path(__file__).with_name("research_mechanisms.py")),
                    "source_adapter_sha256": _hash(Path(__file__).with_name("local_etf_research.py"))}
    runtime_plan = {"protocol_sha256": protocol_hash, "proposal_path": str(proposal_path),
        "authorization_id": authorization_id, "strategy_ids": [baseline_id] + [s["strategy_id"] for s in candidates],
        "candidate_ids": [s["strategy_id"] for s in candidates], "scope": SCOPE,
        "folds": [[start, end] for _, start, end in FOLDS], "scenarios": proposal["scenarios"],
        "budget": {"max_backtests": 72, "max_seconds": 1800}, "code_fingerprints": fingerprints,
        "data_sha256": proposal["data_sha256"], "signal_state_reset_at_fold_start": True,
        "entry_delay": "Shift close-time Boolean entry signals by one additional session in the fixed delay scenario; exits unchanged.",
        "execution": "existing run_backtest, original T+1/fills/costs/low-exit/max-holding engine; no parallel execution architecture",
        "default_engine_snapshot_sha256": baseline["provenance"]["code_fingerprints"]["backtest_sha256"]}
    runtime_key = hashlib.sha256(_json_bytes(runtime_plan)).hexdigest()
    directory = proposal_path.parent / "executions" / runtime_key[:20]
    plan_path = directory / "plan.json"
    plan_hash = _immutable_json(plan_path, runtime_plan)
    output_path = directory / "raw_result.json"
    contract = {"original_goal": "Evaluate three distinct frozen mechanism hypotheses with actual authorized development backtests, preserving old budgets and all failures",
        "required_operations": ["optimization"], "allowed_tools": ["handler:mechanism_development_pilot", "sqlite", "python_standard_library"],
        "paths": {"read": [str(ROOT), str(storage.root), str(Path(data_root).resolve())],
                  "write": [str(storage.root)]},
        "authorization": {"basis": "explicit bounded mechanism research approval", "authorization_id": authorization_id,
                          "protocol_sha256": protocol_hash, "independent_validation": False},
        "expected_outputs": [{"kind": "file", "path": str(output_path)}],
        "assertions": [{"field": "backtest_count", "equals": 72}, {"field": "successful_backtests", "equals": 72},
                       {"field": "registry_recorded", "equals": 3}, {"field": "old_budget_reset", "equals": False}],
        "resource_budget": {"max_operations": 72, "max_seconds": 1800},
        "completion_condition": "72 actual cell receipts, immutable results, candidate gates and Registry/Memory persistence; not a trading certificate",
        "stop_conditions": ["revoked_permission", "invalid_data", "budget_exhausted", "uncertain_effect"], "retry_safe": False}
    task = store.create("mechanism_development_pilot", {"plan_sha256": plan_hash,
        "protocol_sha256": protocol_hash, "authorization_id": authorization_id},
        key="mechanism-pilot:" + plan_hash, max_attempts=1, contract=contract)
    if task["execution_state"] == "COMPLETED_VERIFIED":
        return {"reused": True, "task_id": task["id"], **task["result"]}
    worker = "mechanism-pilot-local"

    def budget_used():
        with closing(connect_database(storage.queue_path, mode="ro")) as db:
            rows = db.execute("SELECT payload,id FROM research_tasks WHERE name='mechanism_development_pilot'").fetchall()
            ids = [tid for body, tid in rows if json.loads(body).get("authorization_id") == authorization_id]
            return sum(db.execute("SELECT count(*) FROM execution_effects WHERE task_id=?", (tid,)).fetchone()[0] for tid in ids)

    def execute(*_):
        if budget_used():
            raise ValueError("this single approval already has cell attempts; reconcile, never reset/replay the budget")
        causal = verify_causality()
        if causal["status"] != "passed":
            raise ValueError("causal signal verification failed")
        # Verify backward compatibility against the exact archived default implementation before market runs.
        old_hash = runtime_plan["default_engine_snapshot_sha256"]
        snapshot = storage.root / "history/artifacts/mechanism_research/engine_source" / old_hash / "backtest.py"
        if _hash(snapshot) != old_hash:
            raise ValueError("archived baseline implementation is unavailable")
        spec = importlib.util.spec_from_file_location("marketlab._frozen_engine_" + old_hash[:16], snapshot)
        historical = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(historical)
        from datetime import timedelta
        invented = [{"date": (date(2018, 1, 1) + timedelta(days=i)).isoformat(), "symbol": "sh.510300",
                     "open": 100 + i / 20, "high": 102 + i / 20, "low": 99 + i / 20,
                     "close": 101 + i / 20, "volume": 100000} for i in range(160)]
        if run_backtest(invented) != historical.run_backtest(invented):
            raise ValueError("default engine behavior differs from archived baseline")
        manager = PermissionManager(DEFAULT_GRANT, DEFAULT_CONSENT)
        _permission(manager)
        old_plan = json.loads((storage.state / "plan.json").read_bytes())
        bars, data_evidence = _load_development_data(Path(data_root), manager, old_plan)
        for symbol in SYMBOLS:
            for _, start, _end in FOLDS:
                prior = [b for b in bars[symbol] if b["date"] < start]
                if len(prior) < 120 or (date.fromisoformat(start) - date.fromisoformat(prior[0]["date"])).days < 180:
                    raise ValueError("insufficient actual feature warm-up: " + symbol + ":" + start)
        running = store.get(task["id"])
        started = time.monotonic()
        cells = []
        for strategy in [baseline] + candidates:
            sid = strategy["strategy_id"]
            mechanism = strategy["parameters"]["structure"]
            for scenario in proposal["scenarios"]:
                for symbol in SYMBOLS:
                    for year, start, end in FOLDS:
                        if time.monotonic() - started >= 1800 or budget_used() >= 72:
                            raise ValueError("approved pilot budget exhausted; no extra trial permitted")
                        if not ledger.check(request)["allowed"]:
                            raise ValueError("authorization revoked during research")
                        effect_key = f"{sid}:{scenario['id']}:{symbol}:{year}"
                        def run_cell(strategy=strategy, scenario=scenario, symbol=symbol, year=year, start=start, end=end,
                                     sid=sid, mechanism=mechanism):
                            head = {"strategy_id": sid, "mechanism": mechanism, "scenario": scenario["id"],
                                    "symbol": symbol, "fold": year, "plan_sha256": plan_hash,
                                    "code_fingerprints": fingerprints, "data_fingerprints": proposal["data_sha256"]}
                            try:
                                rows = [b for b in bars[symbol] if b["date"] <= end]
                                entries = None
                                if sid != baseline_id:
                                    entries = signals(rows, mechanism, evaluation_start=start)
                                elif scenario["extra_entry_delay_sessions"]:
                                    entries = [i >= 20 and b["close"] > max(p["close"] for p in rows[i - 20:i])
                                               for i, b in enumerate(rows)]
                                if scenario["extra_entry_delay_sessions"]:
                                    entries = [False] + entries[:-1]
                                config = {**DEFAULT_CONFIG, "slippage_bps": scenario["slippage_bps"]}
                                measured = _measure_fold(rows, start, end, config, {}, symbol,
                                                         entry_signals=entries, keep_trades=True)
                                trades = measured.pop("trades")
                                if sid == baseline_id and scenario["id"] == "primary":
                                    old = next(f for f in baseline["raw_result"]["folds"] if f["symbol"] == symbol and f["fold"] == year)
                                    if measured != old:
                                        raise ValueError("real primary baseline did not match frozen V4 cell")
                                return {**head, "metrics": measured, "trades": trades,
                                        "execution": {"performed": True, "engine": "marketlab.backtest.run_backtest"}}
                            except Exception as exc:
                                return {**head, "metrics": None, "trades": [],
                                        "execution": {"performed": False, "engine": "marketlab.backtest.run_backtest"},
                                        "error": {"type": type(exc).__name__, "message": str(exc)}}
                        cell = store.effect_once(task["id"], worker, running["token"], effect_key, run_cell)
                        cells.append({"effect_key": effect_key, **cell})
        summaries, evaluations = {}, {}
        for strategy in [baseline] + candidates:
            sid = strategy["strategy_id"]
            own = [c for c in cells if c["strategy_id"] == sid]
            summaries[sid] = {scenario["id"]: _pilot_summary([c for c in own if c["scenario"] == scenario["id"]])
                              for scenario in proposal["scenarios"]
                              if all(c["execution"]["performed"] for c in own if c["scenario"] == scenario["id"])}
        for strategy in candidates:
            sid = strategy["strategy_id"]
            own = [c for c in cells if c["strategy_id"] == sid]
            reasons, insufficient = [], []
            if not all(c["execution"]["performed"] for c in own) or len(summaries[baseline_id]) != 3:
                evaluations[sid] = {"status": "FAILED_TECHNICAL", "accepted": False,
                                    "reasons": ["one or more required cells failed; other mechanisms continued"], "scenarios": summaries[sid]}
                continue
            for scenario, measured in summaries[sid].items():
                control = summaries[baseline_id][scenario]
                if measured["minimum_fold_round_trips"] < 1 or min(measured["round_trips_by_symbol"].values()) < 3:
                    insufficient.append(scenario + ": insufficient per-fold/per-symbol trades")
                if measured["worst_fold_drawdown"] > 0.20:
                    reasons.append(scenario + ": A7 drawdown ceiling exceeded")
                if measured["mean_fold_return"] < control["mean_fold_return"]:
                    reasons.append(scenario + ": mean fold return below matched baseline")
                if measured["worst_fold_drawdown"] > control["worst_fold_drawdown"]:
                    reasons.append(scenario + ": worst fold drawdown above matched baseline")
            primary, control = summaries[sid]["primary"], summaries[baseline_id]["primary"]
            improvements = sum((primary["mean_fold_return"] > control["mean_fold_return"],
                                primary["worst_fold_drawdown"] < control["worst_fold_drawdown"],
                                primary["total_cost"] < control["total_cost"], primary["turnover"] < control["turnover"]))
            if improvements < 2:
                reasons.append("primary: fewer than two objective improvements")
            status = ("REJECTED" if any("A7 drawdown ceiling" in r for r in reasons) else
                      "INCONCLUSIVE" if insufficient else "REJECTED" if reasons else "VALIDATION_PENDING")
            evaluations[sid] = {"status": status, "accepted": not reasons and not insufficient,
                                "reasons": reasons + insufficient, "scenarios": summaries[sid],
                                "independent_validation": False}
        raw_result = {"protocol_sha256": protocol_hash, "plan_sha256": plan_hash, "authorization_id": authorization_id,
            "candidate_count": 3, "backtest_count": len(cells),
            "successful_backtests": sum(c["execution"]["performed"] for c in cells), "cells": cells,
            "evaluations": evaluations, "baseline": summaries[baseline_id], "data_evidence": data_evidence,
            "causal_signal_verification": causal, "default_engine_compatibility": "synthetic parity and six real primary cells match frozen V4",
            "independent_validation": False, "return_basis": "price_only", "old_budget_reset": False}
        raw_hash = _immutable_json(output_path, raw_result)
        memory = ResearchMemory(storage.memory_path)
        recorded, errors = 0, []
        for strategy in candidates:
            sid = strategy["strategy_id"]
            receipt = {"operation": "mechanism_development_evaluation", "strategy_id": sid, "task_id": task["id"],
                "effect_keys": [c["effect_key"] for c in cells if c["strategy_id"] == sid],
                "execution_plan_path": str(plan_path), "plan_sha256": plan_hash,
                "raw_result_path": str(output_path), "raw_result_sha256": raw_hash,
                "authorization_id": authorization_id, "code_fingerprints": fingerprints,
                "data_fingerprints": proposal["data_sha256"],
                "execution": {"performed": evaluations[sid]["status"] != "FAILED_TECHNICAL",
                    "evidence_kind": "real_historical_backtest", "backtest_count": 18, "new_search": True, "registry_loaded": True},
                "evaluation": evaluations[sid]}
            if receipt["execution"]["performed"]:
                try:
                    registry.record_mechanism_evaluation(sid, receipt, key="mechanism-evaluation:" + plan_hash + ":" + sid)
                    recorded += 1
                except Exception as exc:
                    errors.append({"strategy_id": sid, "error": str(exc)})
            memory.save("mechanism-evaluation:" + plan_hash + ":" + sid, "mechanism_development_pilot", {
                "data_version": "local-baostock-development-2018-2021-mechanism-pilot", "source": str(output_path),
                "hypothesis": strategy["hypothesis"], "design": runtime_plan, "parameters": strategy["parameters"],
                "result": receipt, "independent_evaluation": {"status": "not_performed"},
                "failure_reason": evaluations[sid]["reasons"], "recommendations": ["No extra search or independent-OOS claim"],
                "code_fingerprints": fingerprints, "data_fingerprints": proposal["data_sha256"], "permission": ledger.check(request)})
        result = {"execution": {"operations": ["optimization"], "evidence_kind": "optimization"},
            "optimization_performed": True, "backtest_count": len(cells), "successful_backtests": raw_result["successful_backtests"],
            "registry_recorded": recorded, "registry_errors": errors, "plan_sha256": plan_hash,
            "raw_result_sha256": raw_hash, "raw_result": str(output_path), "evaluations": evaluations,
            "old_budget_reset": False, "research_status": "PILOT_BUDGET_EXHAUSTED", "independent_validation": False}
        store.save_evidence("mechanism-pilot:result:" + plan_hash, result)
        return result

    store.run_one({"mechanism_development_pilot": execute}, task_ids={task["id"]}, worker=worker,
                  lease_seconds=1900, permission_callback=lambda _: ledger.check(request), policy_context=ledger.fingerprint())
    final = store.get(task["id"])
    storage.backup()
    return {"task_id": task["id"], "execution_state": final["execution_state"],
            "error": final["error"], "result": final["result"]}


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the frozen local MarketLab V4 strategy optimization")
    parser.add_argument("action", choices=("freeze", "run", "status", "pause", "resume", "stop", "mechanisms"))
    parser.add_argument("--state", type=Path, default=DEFAULT_STATE)
    parser.add_argument("--data-root", type=Path, default=DEFAULT_DATA)
    parser.add_argument("--memory", type=Path, default=V3_MEMORY)
    parser.add_argument("--proposal", type=Path)
    args = parser.parse_args()
    args.state = _validate_state_path(args.state, args.data_root)
    if args.action == "mechanisms":
        if args.proposal is None:
            parser.error("mechanisms requires the explicitly approved --proposal path")
        result = run_mechanism_pilot(args.proposal, args.data_root)
        print(json.dumps(result, ensure_ascii=False))
        if result.get("execution_state") not in (None, "COMPLETED_VERIFIED"):
            raise SystemExit(2)
        return
    if args.action == "freeze":
        StorageManager().verify()
        plan_path = StorageManager().state / "plan.json"
        if not plan_path.is_file():
            raise ValueError("missing frozen plan; explicit recovery required, not a new V4 budget")
        plan, plan_hash = json.loads(plan_path.read_bytes()), _hash(plan_path)
        print(json.dumps({"plan_sha256": plan_hash,
                          "candidate_count": len(plan["candidates"]),
                          "backtest_cap": plan["search"]["backtest_cap"],
                          "scope": plan["scope"]}, ensure_ascii=False))
        return
    if args.action == "run":
        result = tick(args.state, args.data_root, memory_path=args.memory)
        print(json.dumps({"status": result["status"], "run": result["run"],
                          "state": str(args.state), "plan_sha256": result["plan_sha256"]},
                         ensure_ascii=False))
        return
    if args.action == "status":
        tasks = Store(args.state / "queue.sqlite3").list_tasks()
        print(json.dumps({"control": _control(args.state), "tasks": tasks}, ensure_ascii=False))
        return
    state = {"pause": "paused", "resume": "running", "stop": "stopped"}[args.action]
    path = args.state / "control.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + f".{os.getpid()}.tmp")
    temporary.write_bytes(_json_bytes({"state": state}))
    os.replace(temporary, path)
    print(json.dumps({"control": state}, ensure_ascii=False))


if __name__ == "__main__":
    main()
