"""Two pre-declared 2023-only analyses; neither evaluates the revealed test set."""
from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
from statistics import mean

from .backtest import DEFAULT_CONFIG, run_backtest
from .local_etf_research import AUTHORIZATION, load_etfs
from .data_authorization import read_consent
from .research_permissions import DEFAULT_CONSENT


def _digest(path):
    return sha256(Path(path).read_bytes()).hexdigest()


def _inputs(data_root, prior_result):
    consent_raw, consent = read_consent(DEFAULT_CONSENT)
    authorization = json.loads(AUTHORIZATION.read_text())
    # load_etfs hashes the complete frozen snapshots, but analyses below use 2023 bars only.
    bars, evidence = load_etfs(Path(data_root), consent, authorization)
    report = json.loads(Path(prior_result).read_text())
    if (report.get("consent_sha256") != sha256(consent_raw).hexdigest()
            or report.get("authorization_sha256") != _digest(AUTHORIZATION)
            or {s: x["raw_sha256"] for s, x in report["inputs"].items()}
               != {s: x["raw_sha256"] for s, x in evidence.items()}
            or report.get("engine_sha256") != _digest(Path(__file__).with_name("backtest.py"))):
        raise ValueError("prior research is not bound to current frozen data/engine")
    selected = {s: [bar for bar in rows if "2023-01-01" <= bar["date"] <= "2023-12-31"]
                for s, rows in bars.items()}
    return report, selected, evidence


def _common(kind, report_path, evidence, permission, *, hypothesis, design, parameters, result,
            evaluation, failure_reason, recommendations, prior_research_ids):
    code_root = Path(__file__).parent
    return {"kind": kind, "data_version": "frozen-baostock-two-etf-20261024",
            "source": "local BaoStock raw daily snapshots and prior fixed-grid report; price-only",
            "hypothesis": hypothesis, "design": design, "parameters": parameters, "result": result,
            "independent_evaluation": evaluation, "failure_reason": failure_reason,
            "recommendations": recommendations, "prior_research_ids": prior_research_ids,
            "permission": permission,
            "tool_calls": ["PermissionManager.check", "read_consent", "load_etfs",
                           "read_prior_result", "run_backtest" if kind == "validation_cost_sensitivity" else "calculate_forward_10_close",
                           "ResearchMemory.save"],
            "code_fingerprints": {p: _digest(code_root / p) for p in
                                  ("research_tasks.py", "backtest.py", "local_etf_research.py")},
            "data_fingerprints": {"prior_result_sha256": _digest(report_path),
                                  **{s: x["raw_sha256"] for s, x in evidence.items()}}}


def validation_regime_diagnosis(data_root, prior_result, permission, prior_research_ids=()):
    report, bars, evidence = _inputs(data_root, prior_result)
    baseline = report["result"]["baseline"]
    candidate = next(item for item in report["result"]["candidates"] if item["config"] == baseline)
    outcomes = {}
    for symbol, rows in bars.items():
        # Previous-20-close breakouts, one fixed ten-session lookahead for descriptive diagnosis.
        events = [i for i in range(20, len(rows) - 10)
                  if rows[i]["close"] > max(bar["close"] for bar in rows[i - 20:i])]
        next_ten = [rows[i + 10]["close"] / rows[i]["close"] - 1 for i in events]
        validation = candidate["validation"]["per_symbol"][symbol]
        outcomes[symbol] = {"2023_sessions": len(rows), "breakout_observations": len(events),
                            "breakout_next_10_close_mean": mean(next_ten) if next_ten else None,
                            "breakout_next_10_positive_fraction": sum(x > 0 for x in next_ten) / len(next_ten) if next_ten else None,
                            "archived_baseline_price_return": validation["price_return"],
                            "archived_buy_hold_price_return": validation["benchmark_price_return"],
                            "archived_baseline_round_trips": validation["round_trips"]}
    weak_follow_through = all(v["2023_sessions"] > 200 and v["breakout_observations"] >= 3
                              and v["breakout_next_10_close_mean"] < 0
                              and v["breakout_next_10_positive_fraction"] < 0.5
                              for v in outcomes.values())
    # Investigate costs only if the fixed diagnostic supports weak follow-through.
    followups = (["validation_cost_sensitivity"] if weak_follow_through else ["review_regime_hypothesis"])
    return _common("validation_regime_diagnosis", prior_result, evidence, permission,
                   hypothesis="2023 fixed-20-day breakouts exhibit weak follow-through in both ETFs.",
                   design="Retrospective 2023 close-only 20-day high breakout, fixed 10-session forward close; compare archived original validation baseline, no parameter selection.",
                   parameters={"window": "2023", "lookback": 20, "forward_sessions": 10,
                               "strategy_parameters": baseline}, result=outcomes,
                   evaluation={"independent_check": "Each ETF: >200 sessions, >=3 breakout observations, mean 10-session close return <0, positive fraction <0.5.",
                               "passed": weak_follow_through,
                               "limits": ["Overlapping breakout observations are not independent trades", "2023 was already used for historical validation; this is diagnosis, not fresh holdout evidence"]},
                   failure_reason="Weak validation follow-through is descriptive, not causal." if weak_follow_through else "Weak-follow-through hypothesis not supported under fixed diagnostic.",
                   recommendations=[*followups, "independent_future_window_required"],
                   prior_research_ids=list(prior_research_ids))


def validation_cost_sensitivity(data_root, prior_result, permission, prior_research_ids=()):
    report, bars, evidence = _inputs(data_root, prior_result)
    baseline = report["result"]["baseline"]
    scenarios = {}
    for bps in (0, 5, 10):
        scenarios[str(bps)] = {}
        for symbol, rows in bars.items():
            metrics = run_backtest(rows, {**DEFAULT_CONFIG, **baseline, "slippage_bps": bps},
                                   symbol=symbol, permission={"granted": ["derived_historical_use"]})["metrics"]
            scenarios[str(bps)][symbol] = {k: metrics[k] for k in
                                          ("price_return", "total_cost", "total_commission", "total_slippage")}
            scenarios[str(bps)][symbol]["round_trips"] = metrics["trade_count"]
    # This is an execution-assumption perturbation on the 2023 validation period only.
    monotone = all(scenarios["0"][s]["price_return"] >= scenarios["5"][s]["price_return"]
                   >= scenarios["10"][s]["price_return"] for s in bars)
    return _common("validation_cost_sensitivity", prior_result, evidence, permission,
                   hypothesis="Increasing execution slippage degrades original-strategy 2023 validation returns.",
                   design="Fixed original strategy, 2023 validation only; 0/5/10 bps per side, fixed commission schedule; no strategy re-selection and no 2024-2025 evaluation.",
                   parameters={"window": "2023", "slippage_bps": [0, 5, 10],
                               "strategy_parameters": baseline, "commission_rate": 0.0003,
                               "min_commission": 5}, result=scenarios,
                   evaluation={"independent_check": "Increasing slippage must not improve the fixed-strategy return for either ETF.",
                               "passed": monotone,
                               "limits": ["Simplified next-open fill and ETF limit proxy", "Price-only; distributions excluded", "Validation reused only for diagnostics, not independent out-of-sample evidence"]},
                   failure_reason=None if monotone else "Unexpected non-monotonic slippage impact; inspect lot sizing and changed fills.",
                   recommendations=["verify_cash_distributions", "obtain_independent_future_window"],
                   prior_research_ids=list(prior_research_ids))
