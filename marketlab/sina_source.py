"""Sina daily kline endpoint: parse-only, no network here.

The collector records the raw JSON bytes; this module only turns them into bars so the
field meaning and units can be proven offline. Volume is Sina's raw share count, not lots.
"""
from __future__ import annotations

import hashlib
import json
from datetime import date

FIELDS = ("day", "open", "high", "low", "close", "volume")


def _number(text) -> float:
    if isinstance(text, bool) or not isinstance(text, str):
        raise ValueError("sina field is not a quoted number")
    try:
        value = float(text)
    except ValueError as exc:
        raise ValueError(f"sina field is not numeric: {text!r}") from exc
    if value != value or value in (float("inf"), float("-inf")):
        raise ValueError("sina field is not finite")
    return value


def parse_payload(raw: bytes) -> list[dict]:
    """Turn one recorded Sina daily payload into ordered bars."""
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ValueError("sina payload must be valid UTF-8 JSON") from exc
    if not isinstance(payload, list) or not payload:
        raise ValueError("sina payload carries no rows (window longer than the endpoint serves)")
    bars, previous = [], ""
    for record in payload:
        if not isinstance(record, dict) or sorted(record) != sorted(FIELDS):
            raise ValueError("unexpected sina record field set")
        day = record["day"]
        try:
            valid = isinstance(day, str) and date.fromisoformat(day).isoformat() == day
        except ValueError:
            valid = False
        if not valid or day <= previous:
            raise ValueError("sina dates must be ISO YYYY-MM-DD and increase")
        previous = day
        bars.append({"date": day, "open": _number(record["open"]), "high": _number(record["high"]),
                     "low": _number(record["low"]), "close": _number(record["close"]),
                     "volume": _number(record["volume"])})
    return bars


def snapshot_rows(raw: bytes, manifest: dict) -> list[dict]:
    """Parse a stored Sina snapshot and prove it is the bytes the manifest declared."""
    if hashlib.sha256(raw).hexdigest() != manifest.get("bars_sha256"):
        raise ValueError("sina snapshot hash mismatch")
    bars = parse_payload(raw)
    if (bars[0]["date"] != manifest.get("first_date") or bars[-1]["date"] != manifest.get("last_date")
            or len(bars) != manifest.get("rows")):
        raise ValueError("sina snapshot metadata does not match bars")
    return bars
