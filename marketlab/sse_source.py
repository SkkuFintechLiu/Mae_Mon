"""Shanghai Stock Exchange official daily statistics: parse-only, no network here.

The exchange publishes one XML file per trading day with a fixed field set; the
collector records the raw bytes and every hash, this module turns them into rows.
"""
from __future__ import annotations

import hashlib
import xml.etree.ElementTree as ElementTree
from datetime import date

# Fixed schema of the exchange's daily file; a missing or renamed field means the
# published meaning changed, so the parse is refused instead of guessed.
FIELDS = ("instrumentid", "tradingday", "openprice", "highestprice", "lowestprice", "closeprice",
          "preopeninterest", "openinterest", "presettlementprice", "settlementprice",
          "volume", "turnover", "productid")


def _number(text: str) -> float:
    try:
        value = float(text)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"exchange field is not numeric: {text!r}") from exc
    if value != value or value in (float("inf"), float("-inf")):
        raise ValueError("exchange field is not finite")
    return value


def parse_daily(raw: bytes) -> list[dict]:
    """Parse one trading day's official file into per-contract rows."""
    try:
        root = ElementTree.fromstring(raw)
    except ElementTree.ParseError as exc:
        raise ValueError("exchange daily file is not well-formed XML") from exc
    if root.tag != "dailydatas":
        raise ValueError("exchange daily file has an unexpected root element")
    rows = []
    for node in root.findall("dailydata"):
        missing = [field for field in FIELDS if node.find(field) is None]
        if missing:
            raise ValueError(f"exchange daily file is missing fields: {','.join(missing)}")
        values = {field: (node.findtext(field) or "").strip() for field in FIELDS}
        day = values["tradingday"]
        if not (len(day) == 8 and day.isdigit()):
            raise ValueError("exchange trading day is not YYYYMMDD")
        iso = f"{day[:4]}-{day[4:6]}-{day[6:]}"
        date.fromisoformat(iso)
        if not values["instrumentid"] or not values["productid"]:
            raise ValueError("exchange row lacks a contract or product id")
        row = {"date": iso, "contract": values["instrumentid"], "product": values["productid"],
               "traded": False}
        # A contract with no trade that day publishes no open/high/low; settlement still exists.
        traded = values["openprice"] != ""
        row["traded"] = traded
        for field in ("openprice", "highestprice", "lowestprice"):
            row[field] = _number(values[field]) if traded else None
        for field in ("closeprice", "preopeninterest", "openinterest", "presettlementprice",
                      "settlementprice", "volume", "turnover"):
            row[field] = _number(values[field])
        rows.append(row)
    if not rows:
        raise ValueError("exchange daily file has no contracts")
    return rows


def settlement_snapshot_rows(raw: bytes, manifest: dict) -> list[dict]:
    """Parse a stored exchange day and prove it is the bytes the manifest declared."""
    if hashlib.sha256(raw).hexdigest() != manifest.get("bars_sha256"):
        raise ValueError("settlement snapshot hash mismatch")
    rows = parse_daily(raw)
    if (len(rows) != manifest.get("rows") or rows[0]["date"] != manifest.get("first_date")
            or rows[-1]["date"] != manifest.get("last_date")):
        raise ValueError("settlement snapshot metadata does not match rows")
    return rows
