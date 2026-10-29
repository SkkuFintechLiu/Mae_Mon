"""Pure gates for the two frozen exit hypotheses; no data loading or execution."""
from __future__ import annotations

import json
import math
from decimal import Decimal
from statistics import mean

from .trade_attribution import _REQUIRED, _day, _number

_SCENARIOS = [{"id": "primary", "slippage_bps": 5, "extra_entry_delay_sessions": 0},
              {"id": "cost_stress", "slippage_bps": 10, "extra_entry_delay_sessions": 0},
              {"id": "entry_delay_stress", "slippage_bps": 5, "extra_entry_delay_sessions": 1}]
_FOLDS = [[f"{year}-01-01", f"{year}-12-31"] for year in (2019, 2020, 2021)]
_SYMBOLS = ("sh.510300", "sh.510500")


def _close(a, b, label):
    if not math.isclose(_number(a, label), _number(b, label), rel_tol=0, abs_tol=1e-6):
        raise ValueError(label + " does not reconcile")


def validate_accounting_basis(metrics):
    """Deterministic A7/A8 precondition; never promotes historical evidence."""
    from .backtest import validate_price_basis
    basis = metrics.get("price_basis", "raw")
    validate_price_basis([], basis, allow_split_only=True)
    applied, split_only = metrics.get("split_adjustment_applied"), basis == "split_only"
    # Split scale is reconciled only when split_only prices and the applied flag agree; dividends stay unadjusted.
    if (applied is False or (applied is True) != split_only or (metrics.get("splits") and not split_only)
            or metrics.get("dividend_adjusted_prices") is True):
        raise ValueError("unreconciled share-split price and holding scales")
    if (metrics.get("return_basis", "price_only") != "price_only"
            or any(_number(metrics.get(key, 0), key) != 0 for key in ("cash_dividends", "receivables"))):
        raise ValueError("price-only evaluator cannot accept dividend/receivable wealth returns")
    account_fields = {"initial_cash", "ending_equity", "net_profit"}
    if account_fields & metrics.keys():
        if not account_fields <= metrics.keys():
            raise ValueError("incomplete account equity evidence")
        initial, ending, profit = (_number(metrics[key], key) for key in ("initial_cash", "ending_equity", "net_profit"))
        if initial <= 0 or ending < 0:
            raise ValueError("invalid unleveraged account equity")
        _close(ending - initial, profit, "account equity PNL")
        _close(_number(metrics["price_return"], "price return") * initial, profit, "account equity return")


def _trade(raw, start, end):
    if not isinstance(raw, dict) or set(_REQUIRED) - raw.keys():
        raise ValueError("incomplete recorded closed trade")
    signal, entry, exit_ = (_day(raw[key]) for key in ("entry_signal_date", "entry_date", "exit_date"))
    if not signal < entry < exit_ or not start <= entry < exit_ <= end:
        raise ValueError("trade signal, T+1 dates or fold boundary invalid")
    if (type(raw["quantity"]) is not int or raw["quantity"] <= 0
            or type(raw["holding_days"]) is not int or raw["holding_days"] < 2
            or type(raw["forced_liquidation"]) is not bool or not isinstance(raw["reason"], str) or not raw["reason"]):
        raise ValueError("trade quantity, duration, liquidation or exit reason invalid")
    if (raw["reason"] == "end_of_data") != raw["forced_liquidation"]:
        raise ValueError("terminal liquidation flag and exit reason disagree")
    for key in ("entry_price", "exit_price", "entry_reference_price", "exit_reference_price"):
        if _number(raw[key], key) <= 0:
            raise ValueError("positive trade prices required")
    charges = [raw[key] for key in ("entry_commission", "exit_commission", "entry_slippage", "exit_slippage")]
    if any(_number(value, "transaction charge") < 0 for value in charges):
        raise ValueError("negative transaction charge")
    commission = raw["entry_commission"] + raw["exit_commission"]
    slippage = raw["entry_slippage"] + raw["exit_slippage"]
    _close(raw["net_profit"], raw["quantity"] * (raw["exit_price"] - raw["entry_price"]) - commission, "trade net PNL")
    _close(raw["quantity"] * ((raw["exit_reference_price"] - raw["entry_reference_price"]) -
                             (raw["exit_price"] - raw["entry_price"])), slippage, "trade slippage")
    if "total_cost" in raw:
        _close(raw["total_cost"], commission + slippage, "trade total cost")
    return commission, slippage


def _candidate_ledger(cell):
    ledger = cell.get("trade_ledger")
    signals = cell.get("signal_ledger")
    if cell.get("ledger_complete") is not True or not isinstance(ledger, list) or not isinstance(signals, list):
        raise ValueError("complete trade_ledger and signal_ledger required")
    if len(ledger) != len(cell["trades"]):
        raise ValueError("trade ledger count disagrees with raw trades")
    pairs = set()
    for signal in signals:
        if not isinstance(signal, dict):
            raise ValueError("signal ledger requires original/scheduled date rows")
        original = _day(signal["original_signal_date"])
        if signal["scheduled_signal_date"] is not None:
            pairs.add((original, _day(signal["scheduled_signal_date"])))
    ids = set()
    for index, (row, raw) in enumerate(zip(ledger, cell["trades"])):
        required = {"id", "source_index", "symbol", "original_entry_signal_date", "entry_signal_date",
                    "actual_entry_date", "actual_exit_date", "entry_price", "exit_price", "quantity", "reason",
                    "commission", "slippage", "net_price_pnl", "mfe_fraction_from_entry_fill", "mae_fraction_from_entry_fill"}
        if not isinstance(row, dict) or required - row.keys():
            raise ValueError("incomplete attribution trade ledger")
        if (not isinstance(row["id"], str) or not row["id"] or row["id"] in ids
                or type(row["source_index"]) is not int or row["source_index"] != index
                or row["symbol"] != cell["symbol"]):
            raise ValueError("trade ledger identity/source association invalid")
        ids.add(row["id"])
        original, scheduled = _day(row["original_entry_signal_date"]), _day(row["entry_signal_date"])
        if original > scheduled or (original, scheduled) not in pairs:
            raise ValueError("trade is not associated with its original/scheduled signal ledger")
        if "original_entry_signal_date" in raw and original != raw["original_entry_signal_date"]:
            raise ValueError("trade original signal date differs from raw record")
        for field, raw_field in (("entry_signal_date", "entry_signal_date"), ("actual_entry_date", "entry_date"),
                                 ("actual_exit_date", "exit_date"), ("quantity", "quantity"), ("reason", "reason")):
            if row[field] != raw[raw_field]:
                raise ValueError("attribution ledger differs from raw trade: " + field)
        for field, expected in (("entry_price", raw["entry_price"]), ("exit_price", raw["exit_price"]),
                                ("commission", raw["entry_commission"] + raw["exit_commission"]),
                                ("slippage", raw["entry_slippage"] + raw["exit_slippage"]), ("net_price_pnl", raw["net_profit"])):
            _close(row[field], expected, "attribution " + field)
        if (_number(row["mfe_fraction_from_entry_fill"], "MFE") < 0
                or _number(row["mae_fraction_from_entry_fill"], "MAE") > 0):
            raise ValueError("MFE/MAE signs invalid")


def _summaries(cells, mechanism, *, candidate=False):
    expected = {(scenario["id"], symbol, first[:4]) for scenario in _SCENARIOS for symbol in _SYMBOLS for first, _ in _FOLDS}
    if not isinstance(cells, list) or len(cells) != 18:
        raise ValueError("exactly 18 frozen scenario/symbol/fold cells required")
    seen, strategies, by_scenario = set(), set(), {scenario["id"]: [] for scenario in _SCENARIOS}
    for cell in cells:
        identity = (cell["scenario"], cell["symbol"], cell["fold"])
        if (identity not in expected or identity in seen or cell.get("mechanism") != mechanism
                or not isinstance(cell.get("execution"), dict) or cell["execution"].get("performed") is not True
                or not isinstance(cell.get("strategy_id"), str) or not cell["strategy_id"]):
            raise ValueError("cell scope, control mechanism or execution evidence invalid")
        seen.add(identity)
        strategies.add(cell["strategy_id"])
        metrics, trades = cell["metrics"], cell["trades"]
        first, last = cell["fold"] + "-01-01", cell["fold"] + "-12-31"
        if (not isinstance(metrics, dict) or metrics["validation_window"] != [first, last]
                or metrics.get("symbol", cell["symbol"]) != cell["symbol"] or metrics.get("fold", cell["fold"]) != cell["fold"]
                or metrics.get("return_basis", "price_only") != "price_only"
                or not isinstance(trades, list) or type(metrics["round_trips"]) is not int
                or metrics["round_trips"] < 0 or metrics["round_trips"] != len(trades)):
            raise ValueError("cell metrics, window or recorded trade count invalid")
        validate_accounting_basis(metrics)
        _number(metrics["price_return"], "fold return")
        if not 0 <= _number(metrics["max_drawdown"], "fold drawdown") <= 1:
            raise ValueError("invalid fold drawdown")
        if any(_number(metrics[key], key) < 0 for key in ("total_cost", "gross_turnover")):
            raise ValueError("negative fold transaction cost or turnover")
        cost = 0
        for index, raw in enumerate(trades):
            commission, slippage = _trade(raw, first, last)
            cost += commission + slippage
            if index and raw["entry_date"] < trades[index - 1]["exit_date"]:
                raise ValueError("same-side raw trades overlap or are unordered")
        _close(metrics["total_cost"], cost, "fold cost ledger")
        _close(metrics["price_return"] * 100000, sum(raw["net_profit"] for raw in trades), "100000-CNY fold closed-trade return")
        if candidate:
            _candidate_ledger(cell)
        by_scenario[cell["scenario"]].append(cell)
    if seen != expected or len(strategies) != 1:
        raise ValueError("18 cells must describe exactly one registered strategy")
    summaries = {}
    for scenario, rows in by_scenario.items():
        summaries[scenario] = {"mean_fold_return": mean(row["metrics"]["price_return"] for row in rows),
                               "worst_fold_drawdown": max(row["metrics"]["max_drawdown"] for row in rows),
                               "minimum_fold_round_trips": min(row["metrics"]["round_trips"] for row in rows),
                               "round_trips_by_symbol": {symbol: sum(row["metrics"]["round_trips"] for row in rows if row["symbol"] == symbol) for symbol in _SYMBOLS},
                               "total_cost": sum(row["metrics"]["total_cost"] for row in rows),
                               "turnover": mean(row["metrics"]["gross_turnover"] for row in rows),
                               "folds": [{"symbol": row["symbol"], "fold": row["fold"], **row["metrics"]} for row in rows]}
    return summaries


def evaluate_hypothesis(hypothesis, cells, controls, baseline_controls, mechanism_evidence):
    """Apply preregistered development gates; prior controls are never rerun or promoted."""
    result = {"status": "INVALID", "reasons": [], "independent_validation": False,
              "acceptance_upgraded": False, "winner_claim_permitted": False,
              "new_backtests_performed_by_evaluator": 0, "controls_reused": True}
    flags = [hypothesis.get("performance_use_permitted")] if isinstance(hypothesis, dict) else []
    flags += [cell.get("performance_use_permitted") for cell in cells if isinstance(cell, dict)] if isinstance(cells, list) else []
    explicit_flags = [value for value in flags if type(value) is bool]
    flag = False if False in explicit_flags else True if explicit_flags else None
    result.update(performance_use_permitted=flag,
                  performance_basis="not_authorized_performance_basis" if flag is False else "caller_execution_scope_not_authorized_by_evaluator")
    try:
        json.dumps([hypothesis, cells, controls, baseline_controls, mechanism_evidence], allow_nan=False)
        permission_flags = [cell.get("performance_use_permitted") if isinstance(cell, dict) else None for cell in cells]
        if any(value is not None for value in permission_flags) and (
                any(type(value) is not bool for value in permission_flags) or len(set(permission_flags)) != 1):
            raise ValueError("candidate performance permission labels must be consistent booleans")
        name = hypothesis["name"]
        control_name = {"structure_failure_exit": "breakout_only", "signal_anchored_exit_clock": "momentum_hysteresis"}[name]
        contract = hypothesis["evaluation_contract"]
        if (contract["development_folds"] != _FOLDS or contract["scenarios"] != _SCENARIOS
                or type(contract["minimum_round_trips_per_fold"]) is not int or type(contract["minimum_round_trips_per_symbol"]) is not int
                or contract["minimum_round_trips_per_fold"] != 1 or contract["minimum_round_trips_per_symbol"] != 3
                or hypothesis["risk_contract"]["worst_fold_drawdown_ceiling"] != 0.2):
            raise ValueError("frozen development scenarios, windows, sample and drawdown gates may not change")
        candidate = _summaries(cells, name, candidate=True)
        control = _summaries(controls, control_name)
        baseline = _summaries(baseline_controls, "breakout_only")
        if mechanism_evidence is None:
            mechanism_evidence = {}
        if not isinstance(mechanism_evidence, dict):
            raise ValueError("mechanism evidence must be a mapping")
    except (ValueError, KeyError, TypeError) as exc:
        result["reasons"] = ["invalid_evaluation_evidence: " + str(exc)]
        return result
    failures, insufficient, missing = [], [], []
    baseline_noninferiority, comparisons = {}, {}
    for scenario, observed in candidate.items():
        reference, benchmark = control[scenario], baseline[scenario]
        comparisons[scenario] = {"candidate": observed, "control": reference, "baseline": benchmark}
        baseline_noninferiority[scenario] = {"mean_return": observed["mean_fold_return"] >= benchmark["mean_fold_return"],
                                            "worst_drawdown": observed["worst_fold_drawdown"] <= benchmark["worst_fold_drawdown"]}
        if observed["minimum_fold_round_trips"] < contract["minimum_round_trips_per_fold"] or any(
                count < contract["minimum_round_trips_per_symbol"] for count in observed["round_trips_by_symbol"].values()):
            insufficient.append(scenario + ": insufficient per-fold/per-symbol closed trades")
        if observed["mean_fold_return"] < reference["mean_fold_return"]:
            failures.append(scenario + ": mean fold return below matched control")
        if observed["worst_fold_drawdown"] > reference["worst_fold_drawdown"]:
            failures.append(scenario + ": worst fold drawdown above matched control")
        if observed["worst_fold_drawdown"] > hypothesis["risk_contract"]["worst_fold_drawdown_ceiling"]:
            failures.append(scenario + ": frozen 20% drawdown ceiling exceeded")
    prediction = {}
    if name == "structure_failure_exit":
        continuation = mechanism_evidence.get("post_time_exit_net_continuation")
        for scenario in candidate:
            if candidate[scenario]["mean_fold_return"] <= control[scenario]["mean_fold_return"]:
                failures.append(scenario + ": structure hypothesis requires strictly higher mean return")
            value = continuation.get(scenario) if isinstance(continuation, dict) else None
            if type(value) not in (int, float) or not math.isfinite(value):
                missing.append(scenario + ": post-time-exit net continuation unavailable or ambiguous")
            elif value <= 0:
                failures.append(scenario + ": no positive net post-time-exit continuation")
        prediction = {"post_time_exit_net_continuation": continuation}
    else:
        primary, delay = "primary", "entry_delay_stress"
        # Serialized decimal means must not acquire a strict improvement from binary subtraction noise.
        candidate_deterioration = Decimal(str(candidate[primary]["mean_fold_return"])) - Decimal(str(candidate[delay]["mean_fold_return"]))
        control_deterioration = Decimal(str(control[primary]["mean_fold_return"])) - Decimal(str(control[delay]["mean_fold_return"]))
        if candidate[delay]["mean_fold_return"] <= control[delay]["mean_fold_return"]:
            failures.append("clock: delayed return must strictly improve original delayed momentum")
        if candidate_deterioration >= control_deterioration:
            failures.append("clock: primary-to-delay deterioration must strictly shrink")
        prediction = {"candidate_primary_minus_delay": float(candidate_deterioration), "control_primary_minus_delay": float(control_deterioration)}
    result.update(status="INCONCLUSIVE" if insufficient or missing else "REJECTED" if failures else "DEVELOPMENT_SUPPORT",
                  reasons=insufficient + missing + failures, sample_adequate=not insufficient,
                  mechanism_evidence_complete=not missing, scenarios=comparisons,
                  baseline_noninferiority=baseline_noninferiority,
                  baseline_noninferiority_passed=all(all(checks.values()) for checks in baseline_noninferiority.values()),
                  mechanism_prediction=prediction,
                  limitations=["Revealed 2019-2021 development folds are not independent validation or confirmatory evidence.",
                               "DEVELOPMENT_SUPPORT is not acceptance, a winner, or trading authorization; improving a losing control does not establish baseline superiority.",
                               "The evaluator checks supplied receipts and ledgers only; OHLC-derived MFE/MAE and execution authorization remain runner responsibilities."])
    return result
