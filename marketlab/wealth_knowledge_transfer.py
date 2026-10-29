"""Executable synthetic acceptance for applying verified issuer/accounting knowledge."""
from datetime import date, timedelta
import hashlib
from pathlib import Path

from .backtest import run_backtest
from .corporate_actions import split_adjust_bars
from .optimization_evaluation import validate_accounting_basis

TASK = "market_learning_wealth_knowledge_transfer"
KNOWLEDGE = "etf-wealth-code-transfer-v1"
PARENTS = ("etf-corporate-actions-wealth-v1", "etf-dividend-cash-availability-v1")


def build_record(repo, knowledge):
    parents = {item["knowledge_id"]: item for item in knowledge if item.get("knowledge_id") in PARENTS}
    if set(parents) != set(PARENTS) or any(
            item.get("evidence_state", {}).get("numeric_checks") != "DETERMINISTIC_VERIFIED"
            for item in parents.values()):
        raise ValueError("verified wealth and cash-availability knowledge required")
    closes = [10] * 20 + [11, 11] + [10] * 9
    bars = [{"date": (date(2020, 1, 1) + timedelta(days=i)).isoformat(),
             "open": p, "high": p + .1, "low": p - .1, "close": p, "volume": 100000,
             "preclose": 1} for i, p in enumerate(closes)]
    cfg = {"commission_rate": 0, "min_commission": 0, "slippage_bps": 0, "reserve_ratio": 0,
           "initial_cash": 10000}
    event = {"event_id": "synthetic-transfer-only", "symbol": "TEST", "kind": "cash_distribution",
             "status": "synthetic", "registration_date": bars[21]["date"], "ex_date": bars[22]["date"],
             "payment_date": bars[25]["date"], "cash_per_unit_cny": "1"}
    result = run_backtest(bars, cfg, actions=[event], symbol="TEST")
    daily = result["equity"]
    checks = {
        "price_and_wealth_returns_separate": "price_return" not in result["metrics"]
            and result["metrics"]["return_basis"] == "cash_dividend_included_single_price_source",
        "ex_price_drop_offset_by_receivable": daily[22]["equity"] == daily[21]["equity"]
            and float(daily[22]["receivables"]) > 0,
        "receivable_not_spendable": daily[22]["cash"] == daily[21]["cash"]
            and float(daily[25]["receivables"]) > 0 and float(daily[26]["receivables"]) == 0
            and daily[26]["cash"] > daily[25]["cash"],
        "reference_is_not_execution_price": result["trades"][0]["entry_reference_price"] == bars[21]["open"]
            and result["trades"][0]["entry_reference_price"] != bars[21]["preclose"],
    }
    split = {"event_id": "synthetic-split", "symbol": "TEST", "kind": "share_split", "status": "synthetic",
             "processing_date": bars[21]["date"], "ex_date": bars[22]["date"], "ratio": "1.5",
             "fractional_units": "rounded_up_to_whole_share_per_holder"}
    def rejected(call):
        try:
            call()
        except ValueError:
            return True
        return False
    checks["adjusted_price_cash_double_count_rejected"] = all(rejected(
        lambda basis=basis: run_backtest(bars, cfg, actions=[event], symbol="TEST", price_basis=basis))
        for basis in ("qfq", "hfq"))
    checks["unreconciled_split_strategy_rejected"] = rejected(
        lambda: run_backtest(bars, cfg, splits=[split], symbol="TEST"))
    adjusted = split_adjust_bars(bars, [split], "TEST")
    # Beyond the hard refusal: split-only prices plus matching events are the one accepted split basis.
    only = run_backtest(adjusted, cfg, splits=[split], symbol="TEST", price_basis="split_only")
    checks["split_only_strategy_accepted_with_matching_events"] = (
        only["metrics"]["split_adjustment_applied"] is True and only["metrics"]["price_basis"] == "split_only"
        and only["split_adjustment"]["dividend_adjusted"] is False
        and only["split_adjustment"]["split_session_execution_verified"] is False)
    checks["split_only_mismatched_ratio_rejected"] = rejected(lambda: run_backtest(
        adjusted, cfg, splits=[{**split, "ratio": "2"}], symbol="TEST", price_basis="split_only"))
    checks["split_only_double_adjustment_rejected"] = rejected(
        lambda: split_adjust_bars(adjusted, [split], "TEST")) and rejected(lambda: run_backtest(
            [{**row, "close": row["close"] / 1.5} if row["split_adjustment_factor"] != "1" else row
             for row in adjusted], cfg, splits=[split], symbol="TEST", price_basis="split_only"))
    checks["split_only_dividend_adjusted_rejected"] = all(rejected(lambda basis=basis: run_backtest(
        [{**row, "adjustment": basis} for row in adjusted], cfg, splits=[split], symbol="TEST",
        price_basis=basis)) for basis in ("qfq", "hfq"))
    conversion = {"event_id": "synthetic-conversion", "symbol": "TEST", "kind": "share_conversion",
                  "status": "synthetic", "processing_date": bars[21]["date"], "ex_date": bars[22]["date"],
                  "conversion_ratio": "0.28032483", "conversion_ratio_precision": "rounded_to_8_decimal_places",
                  "fractional_units": "truncated_to_whole_unit_per_holder"}
    converted = split_adjust_bars(bars, [conversion], "TEST")
    conversion_result = run_backtest(converted, cfg, splits=[conversion], symbol="TEST", price_basis="split_only")
    conversion_checks = {
        "conversion_split_only_accepted": conversion_result["metrics"]["split_adjustment_applied"] is True
            and conversion_result["metrics"]["splits"][0]["kind"] == "share_conversion"
            and converted[0]["split_adjustment_factor"] == "0.28032483",
        "conversion_round_up_rejected": rejected(lambda: split_adjust_bars(
            bars, [{**conversion, "fractional_units": "rounded_up_to_whole_share_per_holder"}], "TEST")),
        "conversion_mismatched_ratio_rejected": rejected(lambda: run_backtest(converted, cfg,
            splits=[{**conversion, "conversion_ratio": "0.5"}], symbol="TEST", price_basis="split_only")),
        "conversion_raw_strategy_rejected": rejected(lambda: run_backtest(bars, cfg, splits=[conversion], symbol="TEST")),
    }
    if not all(conversion_checks.values()):
        raise ValueError("conversion transfer acceptance failed: " + str(conversion_checks))
    plain = run_backtest(bars, cfg)["metrics"]
    validate_accounting_basis(plain)
    checks["a7_a8_split_only_accepted_when_consistent"] = not rejected(
        lambda: validate_accounting_basis(only["metrics"])) and rejected(
        lambda: validate_accounting_basis({**only["metrics"], "split_adjustment_applied": False}))
    for name, change in (("a7_a8_split_scale_rejected", {"split_adjustment_applied": False}),
                         ("a7_a8_wealth_mislabel_rejected", {"cash_dividends": 100}),
                         ("a7_a8_equity_error_rejected", {"ending_equity": plain["ending_equity"] + 1})):
        checks[name] = rejected(lambda change=change: validate_accounting_basis({**plain, **change}))
    if not all(checks.values()):
        raise ValueError("knowledge transfer acceptance failed: " + str(checks))
    paths = [Path(repo) / "marketlab" / name for name in (
        "wealth_knowledge_transfer.py", "corporate_actions.py", "backtest.py", "reports.py", "optimization_evaluation.py")]
    return {"knowledge_id": KNOWLEDGE, "status": "DETERMINISTIC_VERIFIED",
            "source": {"parent_knowledge": list(PARENTS), "artifacts": [
                {"path": str(p.resolve()), "sha256": hashlib.sha256(p.read_bytes()).hexdigest()} for p in paths]},
            "claim": "Verified wealth mechanisms reject dividend-adjusted price cash accounting and raw-price split strategy evaluation, accept only split-only price series whose markers match the supplied events; price-only gates reject incompatible wealth/equity evidence.",
            "checks": checks, "conversion_checks": conversion_checks, "synthetic_only": True, "market_data_read": False,
            "network_calls": 0, "new_market_backtests": 0, "a6_review": "REVIEW_PENDING",
            "conditions": ["Raw-price (or split-only adjusted) single-account engine and deterministic price-only A7/A8 gates only.",
                           "Declared input metadata must correctly describe price adjustments."],
            "falsification": ["Any accepted adjusted-price/cash double count, premature dividend spending or inconsistent equity invalidates this acceptance."],
            "strategy_impact": ["Do not interpret mechanical ex-prices as wealth losses.",
                                "Split and share-conversion strategy evaluation (including the 2015 conversion ratio) accepts only consistent split-only prices with event-specific rounding metadata; it is not total return or actual investor settlement evidence."],
            "limitations": ["Synthetic regression evidence, not actual investor accounts or market performance.",
                            "Missing or falsely labelled adjustment metadata cannot be inferred reliably from price levels.",
                            "Cash release after the announced payment day remains a conservative model, not verified broker availability.",
                            "A7/A8 checks are deterministic code, not connected model reviews; frozen historical results are preserved."]}
