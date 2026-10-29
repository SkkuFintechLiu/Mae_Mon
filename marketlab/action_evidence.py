"""Verify archived issuer evidence and sum dated cash notices; never adjust prices or grant rights."""
from __future__ import annotations

import hashlib
import json
import re
from datetime import date
from decimal import Decimal
from pathlib import Path

EVENT_KINDS = frozenset({"cash_distribution", "share_split", "share_conversion"})


def _day(value: str) -> str:
    if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
        raise ValueError("an exact ISO date is required")
    return value


def verify_event_evidence(event: dict, *, root: str | Path = ".") -> None:
    """Check declared provenance against archived bytes, not supplier licensing or identity."""
    if event.get("kind") not in EVENT_KINDS:
        raise ValueError("unsupported evidence event kind")
    if event.get("verification") != "issuer_notice_archived" or event.get("evidence_grade") != "primary_issuer_notice":
        raise ValueError("primary issuer evidence is required")
    if not event.get("event_id") or event.get("security_code") != event["symbol"].removeprefix("sh"):
        raise ValueError("event identity is incomplete")
    base = Path(root).resolve()
    notice = (base / event["issuer_notice"]).resolve()
    if not notice.is_relative_to(base):
        raise ValueError("issuer notice must remain inside the evidence root")
    manifest = json.loads(notice.read_text(encoding="utf-8"))
    pdf = (notice.parent / "announcement.pdf").read_bytes()
    text_bytes = (notice.parent / "announcement.txt").read_bytes()
    digest = hashlib.sha256(pdf).hexdigest()
    if not pdf.startswith(b"%PDF") or digest != manifest["pdf_sha256"] or digest != event["original_sha256"]:
        raise ValueError("issuer PDF hash mismatch")
    if hashlib.sha256(text_bytes).hexdigest() != manifest.get("text_sha256", manifest.get("extracted_text_sha256")):
        raise ValueError("issuer text hash mismatch")
    if event["announcement_url"] != manifest["source_url"]:
        raise ValueError("issuer URL mismatch")
    compact = "".join(text_bytes.decode("utf-8").split())
    if event["security_code"] not in compact:
        raise ValueError("security code is absent from issuer notice")
    announced = _day(event["announcement_date"])
    if event["kind"] != "cash_distribution":
        ratio = event.get("conversion_ratio") if event["kind"] == "share_conversion" else event.get("ratio")
        if not isinstance(ratio, str) or not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", ratio) or Decimal(ratio) <= 0:
            raise ValueError("an exact share ratio is required")
        if not re.search(rf"(?<![0-9.]){re.escape(ratio)}(?![0-9.])", compact):
            raise ValueError("issuer share ratio does not match")
        processing = _day(event["processing_date"])
        y, m, d = map(int, processing.split("-"))
        if f"{y}年{m}月{d}日" not in compact:
            raise ValueError("issuer processing date does not match")
        if "price_adjustment_formula" in event:
            raise ValueError("evidence index must not infer a price adjustment formula")
        return
    record, ex, payment = (_day(event[key]) for key in ("registration_date", "ex_date", "payment_date"))
    if not announced <= record < ex <= payment:
        raise ValueError("cash event dates are inconsistent")
    y, m, d = map(int, announced.split("-"))
    publisher = "华泰柏瑞基金管理有限公司" if event["symbol"] == "sh510300" else "南方基金管理股份有限公司"
    if not re.search(rf"(?:公告送出日期[：:]?|{publisher}){y}年{m}月{d}日", compact):
        raise ValueError("issuer announcement date does not match")
    for label, value in (("权益登记日", record), ("除息日", ex), ("现金红利发放日", payment)):
        y, m, d = map(int, value.split("-"))
        if f"{label}{y}年{m}月{d}日" not in compact:
            raise ValueError(f"issuer date does not match: {label}")
    amount = re.search(r"本次分红方案[（(]单位[：:]元/10份基金份额[）)]([0-9.]+)", compact)
    cash = event["cash_per_unit_cny"]
    if not isinstance(cash, str) or not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", cash):
        raise ValueError("cash amount must be an exact decimal string")
    if not amount or Decimal(cash) <= 0 or Decimal(amount[1]) / 10 != Decimal(cash):
        raise ValueError("issuer cash amount does not match")


def cash_dividend_totals(index: dict, symbol: str, *, start_date: str, as_of_date: str,
                         root: str | Path = ".") -> dict:
    """Sum verified notices in an explicit ex-date window, also distinguishing cash paid by cutoff."""
    start, cutoff = _day(start_date), _day(as_of_date)
    if start > cutoff or cutoff > _day(index["as_of_date"]):
        raise ValueError("dividend window exceeds the evidence index cutoff")
    seen, selected = set(), []
    for event in index["events"]:
        if event["kind"] != "cash_distribution":
            continue
        identity = event["symbol"], event["ex_date"]
        if identity in seen:
            raise ValueError("duplicate cash event")
        seen.add(identity)
        if event["symbol"] == symbol and start <= event["ex_date"] <= cutoff:
            verify_event_evidence(event, root=root)
            selected.append(event)
    total = sum((Decimal(e["cash_per_unit_cny"]) for e in selected), Decimal("0"))
    paid = sum((Decimal(e["cash_per_unit_cny"]) for e in selected if e["payment_date"] <= cutoff), Decimal("0"))
    return {"symbol": symbol, "start_date": start, "as_of_date": cutoff, "date_basis": "ex_date",
            "cash_per_unit_cny": format(total, ".4f"), "paid_by_as_of_per_unit_cny": format(paid, ".4f"),
            "event_ids": [e["event_id"] for e in sorted(selected, key=lambda e: e["ex_date"])],
            "performance_permission_granted": False,
            "limitations": ["Nominal notice amounts per unit, not a reinvested return or a constant-holder entitlement.",
                            "Only archived verified events in the stated window; no automatic claim of full-history completeness."]}
