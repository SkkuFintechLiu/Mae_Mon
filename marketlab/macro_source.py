"""World Bank indicator payload to dated observations: parse-only, no network here."""
from __future__ import annotations

from datetime import date
import json
import math


def parse_worldbank(raw: bytes) -> list[dict]:
    """Turn one recorded indicator payload into observations; years with no value are dropped."""
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ValueError("world bank payload must be valid UTF-8 JSON") from exc
    if not isinstance(payload, list) or len(payload) != 2 or not isinstance(payload[1], list):
        raise ValueError("world bank payload is not the documented [metadata, observations] pair")
    observations = {}
    for record in payload[1]:
        if not isinstance(record, dict):
            raise ValueError("world bank observation is not an object")
        year, value = record.get("date"), record.get("value")
        if not (isinstance(year, str) and len(year) == 4 and year.isascii() and year.isdigit()):
            raise ValueError("world bank observation year is not four ASCII digits")
        day = date(int(year), 1, 1).isoformat()
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("world bank observation value is not numeric")
        try:
            value = float(value)
        except OverflowError as exc:
            raise ValueError("world bank observation value is not finite") from exc
        if not math.isfinite(value):
            raise ValueError("world bank observation value is not finite")
        if day in observations and observations[day] != float(value):
            raise ValueError("conflicting duplicate world bank observation")
        observations[day] = float(value)
    if not observations:
        raise ValueError("world bank payload has no published values")
    rows = [{"date": day, "value": value} for day, value in sorted(observations.items())]
    return rows
