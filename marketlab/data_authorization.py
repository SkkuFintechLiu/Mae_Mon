"""Fail-closed local data-rights assertions, separate from research authorization.

A local grant records the operator's claimed permission; it does not verify a license.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
import hashlib
import json
from pathlib import Path


DEFAULT_CONSENT_PATH = "config/data_access_consent.json"
TENCENT_PROVIDER = "Tencent public chart endpoint"


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate data access consent key")
        result[key] = value
    return result


def _day(value):
    try:
        if isinstance(value, str) and date.fromisoformat(value).isoformat() == value:
            return value
    except ValueError:
        pass
    raise ValueError("data access consent requires ISO YYYY-MM-DD dates")


def read_consent(path: str | Path = DEFAULT_CONSENT_PATH) -> tuple[bytes, dict]:
    """Read an explicit granted policy before reading any market-data payload."""
    try:
        with Path(path).open("rb") as source:
            raw = source.read(1_000_001)
    except OSError as exc:
        raise ValueError("data access consent is missing or unreadable") from exc
    if len(raw) > 1_000_000:
        raise ValueError("data access consent exceeds 1 MB")
    try:
        consent = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)
        json.dumps(consent, allow_nan=False)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ValueError("data access consent must be valid UTF-8 JSON") from exc
    if not isinstance(consent, dict) or consent.get("status") != "granted":
        raise ValueError("data access consent is not granted (pending/deny)")
    if type(consent.get("schema_version")) is not int or consent["schema_version"] != 1:
        raise ValueError("unsupported data access consent schema")
    for field in ("provider", "license_or_permission_reference"):
        if not isinstance(consent.get(field), str) or not consent[field].strip():
            raise ValueError(f"data access consent requires {field}")
    symbols = consent.get("symbols")
    if (not isinstance(symbols, list) or not symbols
            or any(not isinstance(symbol, str) or not symbol.strip() for symbol in symbols)
            or len(set(symbols)) != len(symbols)):
        raise ValueError("data access consent requires explicit unique symbols")
    if (_day(consent.get("data_start")) > _day(consent.get("data_end"))
            or consent.get("local_raw_storage") is not True
            or consent.get("derived_historical_use") is not True
            or consent.get("redistribution") is not False):
        raise ValueError("data access consent requires ordered dates, local storage/historical use and no redistribution")
    purposes = consent.get("permitted_purposes")
    allowed_purposes = {"local_historical_research", "derived_historical_use",
                        "source_reconciliation", "isolated_x1_review"}
    if (not isinstance(purposes, list)
            or any(not isinstance(purpose, str) for purpose in purposes)
            or len(set(purposes)) != len(purposes)
            or not set(purposes) <= allowed_purposes
            or "local_historical_research" not in purposes):
        raise ValueError("data access consent requires explicit, unique permitted_purposes including local_historical_research")
    external = consent.get("external_model_processing")
    if type(external) is not bool or external != ("isolated_x1_review" in purposes):
        raise ValueError("data access consent external_model_processing must be bool and match isolated_x1_review purpose")
    # The cutoff is exclusive: no access from retention_until 00:00 UTC onward.
    if _day(consent.get("retention_until")) <= datetime.now(timezone.utc).date().isoformat():
        raise ValueError("data access consent retention_until expired or not strictly in the future (UTC)")
    return raw, consent


def check_data_access(consent: dict, provider: str, symbol: str, start: str, end: str) -> None:
    """Require exact provider/symbol and full coverage of the requested window."""
    first, last = _day(start), _day(end)
    if (provider != consent["provider"] or symbol not in consent["symbols"]
            or first > last or first < consent["data_start"] or last > consent["data_end"]):
        raise ValueError("market data outside data access consent provider/symbol/date scope")


def check_snapshot_access(consent: dict, manifest: dict) -> None:
    try:
        provider, symbol = manifest["provider"], manifest["symbol"]
        first, last = manifest["first_date"], manifest["last_date"]
    except (KeyError, TypeError) as exc:
        raise ValueError("snapshot lacks data access consent scope metadata") from exc
    check_data_access(consent, provider, symbol, first, last)
    requested_start = manifest.get("requested_start", first)
    requested_end = manifest.get("requested_end", last)
    check_data_access(consent, provider, symbol, requested_start, requested_end)
    if requested_start > first or requested_end < last:
        raise ValueError("snapshot dates exceed its requested data window")


def consent_record(raw: bytes, consent: dict) -> dict:
    return {"file": "data_access_consent.json", "sha256": hashlib.sha256(raw).hexdigest(),
            "document": consent}
