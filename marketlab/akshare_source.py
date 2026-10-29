"""AKShare-shaped raw payload to bars: parse already-fetched bytes, no network here.

This module never imports akshare and never fetches anything. The collector in
marketlab/sources.py records AKShare's version, module, real upstream URL and the
raw payload; parsing is split out so it can be verified offline.
"""
from __future__ import annotations

from datetime import date
import hashlib
import json
import re

SCHEMA_VERSION = 1
# Header names AKShare's fund_etf_hist_em returns for adjust="".
COLUMNS = ["日期", "开盘", "收盘", "最高", "最低", "成交量", "成交额", "振幅", "涨跌幅", "涨跌额", "换手率"]


def _raw_value(value) -> float:
    # pandas/numpy scalars stringify as plain numbers; refuse anything else.
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise ValueError("unexpected AKShare cell type")
    text = value if isinstance(value, str) else repr(value)
    if not re.fullmatch(r"-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][-+]?\d+)?", text):
        raise ValueError("AKShare cell is not a plain number")
    return float(text)


def parse_payload(raw: bytes) -> list[dict]:
    """Turn one recorded AKShare daily payload into bars; reject anything ambiguous."""
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ValueError("AKShare payload must be valid UTF-8 JSON") from exc
    if not isinstance(payload, dict) or payload.get("schema_version") != SCHEMA_VERSION:
        raise ValueError("unsupported AKShare payload schema")
    if payload.get("columns") != COLUMNS:
        raise ValueError("unexpected AKShare column set; field meaning is not verified")
    records = payload.get("records")
    if not isinstance(records, list) or not records:
        raise ValueError("AKShare payload has no records")
    rows = {}
    for record in records:
        if not isinstance(record, list) or len(record) != len(COLUMNS):
            raise ValueError("AKShare row must match the recorded column set")
        values = dict(zip(COLUMNS, record))
        day = values["日期"]
        try:
            valid = isinstance(day, str) and date.fromisoformat(day).isoformat() == day
        except ValueError:
            valid = False
        if not valid:
            raise ValueError("AKShare date is not ISO YYYY-MM-DD")
        bar = {"date": day, "open": _raw_value(values["开盘"]), "close": _raw_value(values["收盘"]),
               "high": _raw_value(values["最高"]), "low": _raw_value(values["最低"]),
               "volume": _raw_value(values["成交量"])}
        if day in rows and rows[day] != bar:
            raise ValueError("conflicting duplicate AKShare daily prices")
        rows[day] = bar
    return sorted(rows.values(), key=lambda bar: bar["date"])


def snapshot_rows(raw: bytes, manifest: dict) -> list[dict]:
    """Parse and check a snapshot written by the AKShare collector; verify every hash."""
    if manifest.get("bars_sha256") != hashlib.sha256(raw).hexdigest():
        raise ValueError("AKShare price snapshot hash mismatch")
    bars = parse_payload(raw)
    if (bars[0]["date"] != manifest.get("first_date") or bars[-1]["date"] != manifest.get("last_date")
            or len(bars) != manifest.get("rows")):
        raise ValueError("AKShare snapshot date/row metadata does not match bars")
    sources = manifest.get("sources")
    if not isinstance(sources, list) or not sources:
        raise ValueError("AKShare snapshot lacks per-request sources")
    for source in sources:
        if not isinstance(source, dict) or not re.fullmatch(r"\d{4}", str(source.get("year"))):
            raise ValueError("invalid AKShare snapshot source year")
    return bars
