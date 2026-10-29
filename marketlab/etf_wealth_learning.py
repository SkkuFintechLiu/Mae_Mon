"""Bounded issuer-notice/accounting research; no strategy evaluation or network."""
from __future__ import annotations

import csv
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import io
import json
from pathlib import Path
import re

from .action_evidence import verify_event_evidence
from .corporate_actions import split_units
from .data_authorization import check_data_access, read_consent
from .local_etf_research import EXPECTED_SHA256

TASK = "market_learning_etf_wealth_mechanism"
FOLLOWUP = "market_learning_dividend_cash_availability"
INDEX = "data/actions/issuer_events.json"
LEDGER = "runs/synthetic_settlement_20261021/ACCOUNT_DEMO.json"
QUALITY = "runs/etf_split_reconciliation_20261021/RESULT.json"
CONSENT = "config/data_access_consent.baostock_etf_research.json"
D = Decimal


def _source(root, relative):
    path = (root / relative).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError("evidence path escapes project")
    raw = path.read_bytes()
    return raw, {"path": str(path), "sha256": hashlib.sha256(raw).hexdigest()}


def _notice(root, relative, sources, *, expected_pdf_sha256=None):
    raw, source = _source(root, relative)
    manifest = json.loads(raw)
    parent = str(Path(relative).parent)
    pdf, pdf_source = _source(root, parent + "/announcement.pdf")
    text, text_source = _source(root, parent + "/announcement.txt")
    if (not pdf.startswith(b"%PDF") or pdf_source["sha256"] != manifest["pdf_sha256"]
            or (expected_pdf_sha256 is not None and pdf_source["sha256"] != expected_pdf_sha256)
            or text_source["sha256"] != manifest.get("text_sha256", manifest.get("extracted_text_sha256"))):
        raise ValueError("archived issuer notice integrity failure")
    sources.extend([source, {**pdf_source, "original_url": manifest["source_url"]}, text_source])
    return "".join(text.decode("utf-8").split())


def _percent(value):
    return str((value * 100).quantize(D("0.000001")))


def _cash_rows(root, sources):
    raw, source = _source(root, INDEX)
    index = json.loads(raw)
    sources.append(source)
    events = []
    for event in index["events"]:
        if event["kind"] != "cash_distribution":
            continue
        verify_event_evidence(event, root=root)
        text = _notice(root, event["issuer_notice"], sources)
        events.append({**event, "cash_only_text_verified": "现金" in text and "登记在册" in text})
    if not events or not all(e["cash_only_text_verified"] for e in events):
        raise ValueError("cash entitlement text missing")
    return index, events


def _prices(data_root, consent, code, days, adjustment, sources):
    check_data_access(consent, "baostock", "sh." + code, min(days), max(days))
    path = data_root / "daily" / adjustment / (code + ".csv")
    if path.is_symlink():
        raise ValueError("symlinked price input")
    raw = path.read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    if adjustment == "raw" and sha != EXPECTED_SHA256[code]:
        raise ValueError("frozen raw ETF snapshot changed")
    sources.append({"path": str(path.resolve()), "sha256": sha, "selected_dates": sorted(days),
                    "adjustment": adjustment, "use": "event accounting/quality diagnostic, not strategy evaluation"})
    rows = {}
    for row in csv.DictReader(io.StringIO(raw.decode("utf-8-sig"))):
        if row["date"] not in days:
            continue
        if row["date"] in rows or row["symbol"] != code or row["tradestatus"] != "1":
            raise ValueError("invalid or duplicate event price row")
        values = {key: D(row[key]) for key in ("close", "preclose", "open")}
        if any(not value.is_finite() or value <= 0 for value in values.values()):
            raise ValueError("invalid event price")
        rows[row["date"]] = values
    if set(rows) != set(days):
        raise ValueError("missing event price dates")
    return rows


def _record(knowledge_id, mechanism, sources):
    return {"knowledge_id": knowledge_id, "status": "FACT", "claim": mechanism,
            "mechanism": mechanism, "source": {"artifacts": sources},
            "observed_at": "2026-10-26", "network_calls": 0, "new_market_backtests": 0,
            "a6_review": "REVIEW_PENDING", "empirical_result": None,
            "evidence_state": {"source_integrity": "VERIFIED_ARCHIVED_BYTES",
                               "numeric_checks": "DETERMINISTIC_VERIFIED",
                               "market_causal_identification": "NOT_PERFORMED",
                               "actual_investor_wealth_or_receipt": "INCONCLUSIVE"},
            "conditions": ["Only the named historical notices and supplied data version are covered.",
                           "Conditional holder: owns entitled units at registration close; no intervening trades, fees or reinvestment.",
                           "Receivables are recognized at face value for this nominal accounting comparison, not cash available to trade.",
                           "Operator local-use grant is not independently verified supplier/upstream licensing."],
            "alternatives": ["Trading prices also respond to market news, liquidity and ETF premium/discount; arithmetic does not identify these causes.",
                             "Vendor adjustment conventions or processing errors can change apparent jumps; the root vendor defect is not identified.",
                             "Real holder taxes, fees, registration, rounding and settlement can differ from the conditional illustration."],
            "falsification": ["Different original notice, dates, amounts, ratio or source hash invalidates this version.",
                              "A broker/custodian ledger inconsistent with the assumed holdings or cash dates invalidates the holder illustration.",
                              "Failure of the stated decimal identities rejects the corresponding numerical check."],
            "limitations": ["FACT covers source-specific notice terms and computed identities, not a causal or profitable strategy claim.",
                            "No actual investor account statement or independently archived exchange reference-price original is established.",
                            "Existing 2022 exclusion and 510500 2024-2025 strategy-quality blocks are unchanged; no test selection or reopening.",
                            "A6 semantic review remains pending; no raw data sent to an external model."]}


def build_mechanism_record(root: Path, data_root: Path):
    sources = [_source(root, "marketlab/etf_wealth_learning.py")[1]]
    consent_raw, consent = read_consent(root / CONSENT)
    sources.append({"path": str((root / CONSENT).resolve()), "sha256": hashlib.sha256(consent_raw).hexdigest()})
    if "derived_historical_use" not in consent["permitted_purposes"]:
        raise ValueError("derived historical use is not permitted")
    index, cash = _cash_rows(root, sources)
    record = _record("etf-corporate-actions-wealth-v1", "现金分红将部分基金权益转为应收/现金；拆分改变计量单位，单价变化不等于持有人财富变化。", sources)
    record["participants"] = ["ETF登记在册持有人", "基金管理人/托管人", "中国结算", "指定交易券商", "二级市场买卖双方"]
    record["economic_behavior"] = "管理人分配现金或委托变更份额登记，结算机构/券商划款；投资者在市场交易的价格仍由交易决定。"
    record["time_relationship"] = "Announcement precedes registration close; ex-date recognizes the conditional receivable; announced payment is later. Split registration occurs at 2022-08-26 close; result/query availability is 2022-08-29."
    record["event_index_status"] = {"status": index["status"], "not_for_backtest_until_complete": index["not_for_backtest_until_complete"],
                                    "full_history_completeness": "NOT_ESTABLISHED; no event promotion or ledger authorization"}
    record["cash_event_terms"] = [{key: e[key] for key in ("event_id", "symbol", "announcement_date", "registration_date", "ex_date", "payment_date", "cash_per_unit_cny")} for e in cash]
    record["cash_examples"] = []
    for symbol, ex_day in (("sh510300", "2023-01-16"), ("sh510500", "2024-05-17")):
        event = next(e for e in cash if e["symbol"] == symbol and e["ex_date"] == ex_day)
        days = {event["registration_date"], ex_day}
        prices = _prices(data_root, consent, symbol[2:], days, "raw", sources)
        before, after = prices[event["registration_date"]]["close"], prices[ex_day]["close"]
        dividend = D(event["cash_per_unit_cny"])
        reference = prices[ex_day]["preclose"]
        if before - dividend != reference:
            raise ValueError("cash ex-reference identity failed")
        price_change, wealth_change = after - before, after + dividend - before
        units = 1000  # shortcut: illustrative entitled holding, replace only with a verified actual account ledger.
        record["cash_examples"].append({"event_id": event["event_id"], "units": units,
            "holding_kind": "conditional illustration, not an actual investor", "close_before_cny": str(before),
            "close_ex_cny": str(after), "cash_per_unit_cny": str(dividend),
            "vendor_ex_reference_cny": str(reference), "actual_ex_open_cny": str(prices[ex_day]["open"]),
            "reference_identity": "previous close - dividend = vendor preclose; not an independently verified exchange rule",
            "price_change_cny": str(units * price_change), "nominal_wealth_change_cny": str(units * wealth_change),
            "ex_date_dividend_receivable_cny": str(units * dividend), "ex_date_dividend_spendable_cash_cny": "0",
            "price_return_pct": _percent(price_change / before),
            "conditional_wealth_return_pct": _percent(wealth_change / before),
            "reference_based_move_pct": _percent(after / reference - 1),
            "identity_residual_cny": str(wealth_change - price_change - dividend),
            "formula": "W=N*P+cash+dividend_receivable; ΔW=N*(P_ex-P_before)+N*d; not reinvested total return"})
        if symbol == "sh510500":
            adjusted = {}
            for kind in ("qfq", "hfq"):
                try:
                    rows = _prices(data_root, consent, symbol[2:], days, kind, sources)
                except FileNotFoundError:
                    adjusted[kind] = {"status": "INCONCLUSIVE", "reason": "local adjusted file missing"}
                    continue
                jump = rows[ex_day]["close"] / rows[event["registration_date"]]["close"] - 1
                adjusted[kind] = {"close_change_pct": _percent(jump), "status": "OBSERVED_ADJUSTED_CLOSE_CHANGE_NOT_VALIDATED",
                                  "vendor_adjustment_explanation": "INCONCLUSIVE; no verified provider adjustment formula",
                                  "cleared_for_total_return": False}
            record["adjusted_price_quality"] = adjusted
    split = next(e for e in index["events"] if e["kind"] == "share_split")
    verify_event_evidence(split, root=root)
    plan = _notice(root, split["issuer_notice"], sources)
    result = _notice(root, split["result_issuer_notice"], sources,
                     expected_pdf_sha256=split["result_original_sha256"])
    if not all(term in plan and term in result for term in ("1.14539", "上进位", "基金管理人弥补")):
        raise ValueError("split rounding/funding terms absent")
    match = re.search(r"拆分前的基金份额总额为([0-9,]+\.\d+)份，拆分前的基金份额净值为([0-9.]+)元；.*?拆分后的基金份额总额为([0-9,]+\.\d+)份，拆分后的基金份额净值为([0-9.]+)元", result)
    if not match:
        raise ValueError("split-result totals/NAV not found")
    total_before, nav_before, total_after, nav_after = (D(s.replace(",", "")) for s in match.groups())
    ratio = D(split["ratio"])
    ratio_match = re.search(r"基金资产净值为([0-9,]+\.\d+)元，该日本基金基金份额总数为([0-9,]+\.\d+)份，该日中证500指数收盘点位为([0-9.]+)", plan)
    if not ratio_match:
        raise ValueError("split ratio calculation inputs absent")
    assets, units, index_level = (D(s.replace(",", "")) for s in ratio_match.groups())
    calculated_ratio = (assets / units / (index_level / 1000)).quantize(D("0.00001"), rounding=ROUND_HALF_UP)
    if calculated_ratio != ratio:
        raise ValueError("issuer split ratio formula failed")
    rounding_units = total_after - total_before * ratio
    # Manager-funded ceiling units break literal asset conservation; rounded NAVs only bound reconciliation.
    residual = total_after * nav_after - total_before * nav_before
    rounding_bound = (total_after + total_before) * D("0.00005")
    funding_proxy = rounding_units * nav_after
    unit_scale_residual = nav_before - ratio * nav_after
    if rounding_units < 0 or abs(unit_scale_residual) > (1 + ratio) * D("0.00005"):
        raise ValueError("issuer unit/NAV scaling exceeds declared precision")
    record["split_check"] = {"event_id": split["event_id"], "processing_date": split["processing_date"],
        "query_available_date": split["result_announcement_date"], "ratio": str(ratio), "formula_ratio_verified": str(calculated_ratio),
        "units_before": str(total_before), "units_after": str(total_after), "nav_before_cny": str(nav_before),
        "nav_after_cny": str(nav_after), "nav_not_market_price": True,
        "nominal_total_units_above_unrounded_ratio": str(rounding_units),
        "rounded_nav_product_residual_cny": str(residual), "nav_rounding_error_bound_cny": str(rounding_bound),
        "rounding_funding_proxy_cny": str(funding_proxy), "residual_after_funding_proxy_cny": str(residual - funding_proxy),
        "funding_proxy_scope": "extra ceiling units * rounded post NAV; not an observed actual funding receipt",
        "unit_nav_scaling_residual_cny": str(unit_scale_residual),
        "unit_nav_scaling_tolerance_cny": str((1 + ratio) * D("0.00005")),
        "exact_asset_conservation": "INCONCLUSIVE: NAV is rounded and manager contributes rounding funding",
        "illustrative_holder": {**split_units(1000, split["ratio"]),
            "before_reported_nav_value_cny": str(1000 * nav_before),
            "after_reported_nav_value_cny": str(split_units(1000, split["ratio"])["after_units"] * nav_after),
            "scope": "conditional NAV valuation, not market-price wealth; small rounding/funding effects are not zero"},
        "mechanical_unit_price_change_pct": _percent(1 / ratio - 1),
        "mechanical_price_scope": "algebraic fixed-value benchmark only; not the actual exchange price or observed return",
        "rounding": "per holder ceiling; manager funds rounding, not a cash debit to investor"}
    conversion = next(e for e in index["events"] if e["kind"] == "share_conversion")
    verify_event_evidence(conversion, root=root)
    conversion_text = _notice(root, conversion["issuer_notice"], sources)
    if "小数部分舍去" not in conversion_text:
        raise ValueError("2015 conversion truncation terms absent")
    record["separate_2015_conversion"] = {"ratio": conversion["conversion_ratio"], "rounding": "truncate, not 2022 ceiling",
        "known_by_date": conversion["announcement_date"], "processing_date": conversion["processing_date"],
        "investor_realized_wealth": "INCONCLUSIVE; no actual holdings/price ledger"}
    raw, source = _source(root, LEDGER)
    sources.append(source)
    ledger = json.loads(raw)
    journal = ledger["final"]["journal"]
    cash_rebuilt = D(ledger["initial_cash"]) + sum((D(e["cash_delta"]) for e in journal), D(0))
    units_rebuilt = sum(e["units_delta"] for e in journal)
    if ledger["mode"] != "SYNTHETIC_ONLY" or cash_rebuilt != D(ledger["final"]["cash"]) or units_rebuilt != ledger["final"]["units"]:
        raise ValueError("synthetic cash/share ledger replay failed")
    record["existing_ledger_check"] = {"mode": ledger["mode"], "cash_rebuilt_cny": str(cash_rebuilt),
        "units_rebuilt": units_rebuilt, "journal_entries": len(journal), "real_investor_evidence": False,
        "warning": "Demo contains invented immediate cash and rounding compensation; not issuer settlement rules."}
    raw, source = _source(root, QUALITY)
    sources.append(source)
    quality = json.loads(raw)
    record["prior_quality_context"] = {"source_sha256": source["sha256"],
        "preclose_is_exchange_original": quality["preclose_is_exchange_original"],
        "independence_verified": quality["comparison"]["independence_verified"],
        "use": "archived prior diagnostic only; no new cross-source reconciliation"}
    record["trading_research_impact"] = ["Use entitlement, receivable and paid-cash states separately; never book the same dividend twice or spend receivables prematurely.",
        "A raw close-return drop is not automatically an economic loss; vendor pctChg/reference return is not holder wealth return.",
        "Do not treat split-induced unit-price changes as momentum/crash signals; update units under event-specific rounding.",
        "Do not combine unexplained adjusted prices with a cash ledger: this can introduce phantom returns or double counting.",
        "Keep existing quality/selection gates; this diagnostic is not permission to restore excluded windows."]
    record["market_data_read"] = True
    return record


def build_cash_availability_record(root: Path, parent):
    if parent.get("knowledge_id") != "etf-corporate-actions-wealth-v1" or not parent.get("cash_examples"):
        raise ValueError("verified ETF mechanism parent required")
    sources = [_source(root, "marketlab/etf_wealth_learning.py")[1]]
    _, events = _cash_rows(root, sources)
    record = _record("etf-dividend-cash-availability-v1", "分红应收与可支配现金不是同一状态；除息日确认权益不代表当日到账或可再投资。", sources)
    record["parent_knowledge_id"] = parent["knowledge_id"]
    record["participants"] = ["登记在册持有人", "基金管理人", "中国结算", "指定交易券商"]
    record["economic_behavior"] = "公告规定登记资格与结算路径，资金在发放日经券商提供给符合条件的持有人。"
    cases = []
    for example in parent["cash_examples"]:
        event = next(e for e in events if e["event_id"] == example["event_id"])
        text = _notice(root, event["issuer_notice"], sources)
        if not all(term in text for term in ("指定交易", "不计息", "第二个交易日")):
            raise ValueError("conditional payment route terms missing")
        entitlement = D(event["cash_per_unit_cny"]) * example["units"]
        lag = (date.fromisoformat(event["payment_date"]) - date.fromisoformat(event["ex_date"])).days
        if lag <= 0:
            raise ValueError("selected event has no positive receivable interval")
        cases.append({"event_id": event["event_id"], "registration_date": event["registration_date"],
            "ex_date": event["ex_date"], "announced_payment_date": event["payment_date"],
            "calendar_days_ex_to_payment": lag, "conditional_entitlement_cny": str(entitlement),
            "ex_day_receivable_cny": str(entitlement), "ex_day_new_dividend_cash_cny": "0",
            "payment_transition": {"receivable_delta_cny": str(-entitlement), "cash_delta_cny": str(entitlement),
                                   "wealth_delta_from_transfer_cny": "0"},
            "early_reinvestment_overstatement_cny": str(entitlement),
            "undesignated_holder": "issuer says held without interest; available on second trading day after designated trading confirmed",
            "actual_broker_credit_date": "INCONCLUSIVE"})
    raw, trace_source = _source(root, "runs/synthetic_settlement_20261021/SETTLEMENT_DEMO.json")
    sources.append(trace_source)
    demo = json.loads(raw)
    trace = demo["trace"]
    if demo["mode"] != "SYNTHETIC_ONLY" or any(D(row["available"]) != D(row["cash"]) - D(row["reserved"]) for row in trace):
        raise ValueError("synthetic available-cash identity failed")
    recognize_index = next(i for i, row in enumerate(trace) if row["kind"] == "recognize_dividend")
    before, recognize = trace[recognize_index - 1], trace[recognize_index]
    before_pay, paid = trace[-2:]
    if (paid["kind"] != "pay_dividend" or D(recognize["cash"]) != D(before["cash"])
            or D(recognize["receivables"]) <= 0 or D(paid["receivables"]) != 0
            or D(paid["cash"]) - D(before_pay["cash"]) != D(before_pay["receivables"])):
        raise ValueError("synthetic receivable/cash transfer identity failed")
    record["existing_settlement_trace_check"] = {"mode": demo["mode"], "trace_rows": len(trace),
        "recognition_cash_cny": recognize["cash"], "recognition_receivable_cny": recognize["receivables"],
        "pre_payment_cash_cny": before_pay["cash"], "paid_cash_cny": paid["cash"],
        "status": "ARCHIVED_SYNTHETIC_TRACE_IDENTITY_VERIFIED", "actual_account_evidence": False}
    record["calculations"] = cases
    record["time_relationship"] = "announcement <= registration < ex < announced payment in selected cases; calendar gaps are not exchange-session counts"
    record["trading_research_impact"] = ["A cash-aware backtest must separate accrual P&L from purchasing power.",
        "Use actual eligibility/credit dates before reinvestment; payment converts receivable to cash, not a second profit.",
        "The synthetic immediate-cash demo is not valid evidence for real ex-date reinvestment."]
    record["market_data_read"] = False
    return record
