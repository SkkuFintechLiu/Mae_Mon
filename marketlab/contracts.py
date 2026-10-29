"""Economic meaning of a series, and how far its data has actually been established.

Two separate axes, deliberately not one ladder:
  dataset type  — what the numbers mean (a yield is not a tradeable close).
  lifecycle     — how much has been proven (discovery, fetch, checks, research use).
"""
from __future__ import annotations

import calendar
import math
from datetime import date, datetime, timedelta

DISCOVERED = "DISCOVERED"
FETCHED = "FETCHED"
QUALITY_CHECKED = "QUALITY_CHECKED"
LICENSED_RESEARCH = "LICENSED_RESEARCH"
CROSS_VERIFIED = "CROSS_VERIFIED"
PERFORMANCE_ELIGIBLE = "PERFORMANCE_ELIGIBLE"
LIFECYCLE_RANK = {DISCOVERED: 0, FETCHED: 1, QUALITY_CHECKED: 2, LICENSED_RESEARCH: 3,
                  CROSS_VERIFIED: 4, PERFORMANCE_ELIGIBLE: 5}
# The one state that is a permission rather than an evidence level: it needs both.
PERFORMANCE_ELIGIBLE_ALIAS = "RESEARCH_ELIGIBLE"

# name -> (observed fields, traded in a market, permission required to use in performance)
DATASET_TYPES = {
    "EQUITY_OHLCV": (("date", "open", "high", "low", "close", "volume"), True, True),
    # qfq prices are rewritten by later corporate actions, so they cannot carry a past backtest.
    "ETF_OHLCV": (("date", "open", "high", "low", "close", "volume"), True, True),
    "ETF_OHLCV_QFQ": (("date", "open", "high", "low", "close", "volume"), True, False),
    "FUTURES_TRADE_OHLCV": (("date", "open", "high", "low", "close", "volume"), True, True),
    "FUTURES_SETTLEMENT": (("date", "settlement"), True, True),
    "FX_QUOTE": (("date", "value"), True, False),
    "FIXING": (("date", "value"), False, False),
    "INTEREST_RATE_YIELD": (("date", "value"), False, False),
    "EQUITY_INDEX": (("date", "open", "high", "low", "close", "volume"), False, False),
    "MACRO_OBSERVATION": (("date", "value"), False, False),
    "CORPORATE_ACTION": (("date",), False, False),
    # Settlement days carry no open/high/low, so they need their own field check.
    "FUTURES_SETTLEMENT_DAY": (("volume", "openinterest"), True, True),
}
INDEX_PREFIX = "idx"


def dataset_type_for(symbol: str, adjustment: str | None) -> str:
    """Derive the declared type; an OHLC symbol with no adjustment meaning cannot be priced."""
    if symbol.startswith(INDEX_PREFIX):
        return "EQUITY_INDEX"
    if adjustment == "not_applicable":
        return "MACRO_OBSERVATION"
    if adjustment in {"none", "qfq", "hfq"}:
        tradable = "ETF_OHLCV" if symbol.startswith(("sh", "sz")) and symbol[2:].isdigit() else "EQUITY_OHLCV"
        return f"{tradable}_QFQ" if adjustment in {"qfq", "hfq"} else tradable
    raise ValueError(f"cannot infer dataset type for {symbol!r} with adjustment {adjustment!r}")


def _number(value) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        raise ValueError("observation values must be finite numbers")
    return float(value)


def validate_window(observations: list[dict], dataset_type: str) -> None:
    """Check a series against the rules of its own meaning. OHLC rules apply only to OHLC data."""
    if dataset_type not in DATASET_TYPES:
        raise ValueError(f"unknown dataset type {dataset_type!r}")
    fields = DATASET_TYPES[dataset_type][0]
    if not observations:
        raise ValueError("empty series")
    previous = ""
    for row in observations:
        current = date.fromisoformat(row["date"]).isoformat()
        if current <= previous:
            raise ValueError("observation dates must increase")
        previous = current
        if "value" in fields:
            value = _number(row.get("value"))
            if dataset_type == "INTEREST_RATE_YIELD" and not -20.0 < value < 100.0:
                raise ValueError("yield level is not a plausible percent")
            if dataset_type == "FX_QUOTE" and value <= 0:
                raise ValueError("fx quote must be positive")
            continue
        prices = [_number(row.get(key)) for key in ("open", "high", "low", "close")]
        volume = _number(row.get("volume"))
        if any(price <= 0 for price in prices) or volume < 0:
            raise ValueError("prices must be positive and volume non-negative")
        if row["low"] > min(row["open"], row["close"]) or row["high"] < max(row["open"], row["close"]):
            raise ValueError("invalid OHLC range")


def performance_permission_required(dataset_type: str) -> bool:
    return DATASET_TYPES[dataset_type][2]


def lifecycle(*, declared: str, fetched: bool, quality: str | None,
              permission: str | None, independence: str | None) -> str:
    """Highest state the evidence supports.

    Licensed research needs a granted licence; cross-verification needs an independent second
    source; performance eligibility needs both, so a licensed series without a second source
    stays usable for descriptive research instead of being excluded entirely.
    """
    if declared == PERFORMANCE_ELIGIBLE_ALIAS:
        declared = PERFORMANCE_ELIGIBLE
    if declared not in LIFECYCLE_RANK:
        raise ValueError("unknown lifecycle declaration")
    if quality is not None and quality not in {"pass", "fail"}:
        raise ValueError("quality must be pass, fail, or None")
    if independence not in {None, "verified", "unverified"}:
        raise ValueError("independence must be verified, unverified, or None")
    reached = DISCOVERED
    if fetched:
        reached = FETCHED
    if fetched and quality == "pass":
        reached = QUALITY_CHECKED
    if reached == QUALITY_CHECKED and permission == "granted":
        reached = LICENSED_RESEARCH
        if independence == "verified":
            reached = CROSS_VERIFIED
            if LIFECYCLE_RANK[declared] >= LIFECYCLE_RANK[PERFORMANCE_ELIGIBLE]:
                reached = PERFORMANCE_ELIGIBLE
    return min((reached, declared), key=LIFECYCLE_RANK.__getitem__)


# Macro frequency belongs to the series, not its economic data type.
FREQUENCY = {"EQUITY_OHLCV": "daily", "ETF_OHLCV": "daily", "ETF_OHLCV_QFQ": "daily",
             "FUTURES_TRADE_OHLCV": "daily",
             "FUTURES_SETTLEMENT": "daily", "FX_QUOTE": "daily", "FIXING": "daily",
             "INTEREST_RATE_YIELD": "daily", "EQUITY_INDEX": "daily", "MACRO_OBSERVATION": "unknown",
             "CORPORATE_ACTION": "event"}
SERIES_FREQUENCIES = frozenset({"daily", "weekly", "monthly", "quarterly", "annual", "unknown"})
# Read-only compatibility for the two identified legacy series; never rewrite their manifests.
_LEGACY_FREQUENCIES = {("fred.series.observations.v1", "GDPC1"): "quarterly",
                       ("api.worldbank.org.v2.indicator", "wbCHN.NY.GDP.MKTP.CD"): "annual"}


def frequency_of(manifest: dict) -> str:
    key = (manifest.get("adapter"), manifest.get("series_id") or manifest.get("symbol"))
    known = _LEGACY_FREQUENCIES.get(key)
    if "frequency" in manifest:
        frequency = manifest["frequency"]
        if not isinstance(frequency, str) or frequency not in SERIES_FREQUENCIES:
            raise ValueError("unsupported series frequency")
        if known and frequency != known:
            raise ValueError("series frequency conflicts with identified series")
        return frequency
    dataset_type = manifest.get("dataset_type")
    if not dataset_type:
        try:
            dataset_type = dataset_type_for(manifest.get("symbol", ""), manifest.get("adjustment"))
        except ValueError:
            dataset_type = None
    return known or FREQUENCY.get(dataset_type, "unknown")


def _period_end(day: str, frequency: str) -> str:
    if day == "unknown" or frequency == "unknown":
        return "unknown"
    start = date.fromisoformat(day)
    if frequency == "daily":
        return start.isoformat()
    if frequency == "weekly":
        return (start + timedelta(days=6)).isoformat()
    if start.day != 1 or (frequency == "annual" and start.month != 1) or (
            frequency == "quarterly" and start.month not in {1, 4, 7, 10}):
        raise ValueError("observation date is not the declared period start")
    month = 12 if frequency == "annual" else start.month + (2 if frequency == "quarterly" else 0)
    return date(start.year, month, calendar.monthrange(start.year, month)[1]).isoformat()


def temporal_metadata(manifest: dict) -> dict:
    """Describe period bounds separately from publication, version and retrieval time."""
    declared = manifest.get("temporal_metadata", {})
    if not isinstance(declared, dict):
        raise ValueError("temporal_metadata must be an object")
    frequency = frequency_of(manifest)
    key = (manifest.get("adapter"), manifest.get("series_id") or manifest.get("symbol"))
    role = declared.get("observation_date_role", "period_start" if key in _LEGACY_FREQUENCIES else "unknown")
    if role not in {"period_start", "period_end", "observation_date", "unknown"}:
        raise ValueError("unknown observation date role")
    first = manifest.get("first_date") or "unknown"
    last = manifest.get("last_date") or "unknown"
    start = first if role == "period_start" else "unknown"
    end = _period_end(last, frequency) if role == "period_start" else "unknown"
    realtime_start = manifest.get("realtime_start")
    realtime_end = manifest.get("realtime_end") or realtime_start
    version = realtime_start if realtime_start and realtime_start == realtime_end else "unknown"
    result = {"observation_date_role": role, "observation_period_start": start,
              "observation_period_end": end, "release_timestamp": "unknown",
              "release_timezone": "unknown", "historical_version_date": version,
              "retrieved_at": manifest.get("retrieved_at") or "unknown"}
    for field in ("observation_period_start", "observation_period_end", "historical_version_date", "retrieved_at"):
        if result[field] != "unknown" and declared.get(field, result[field]) not in (result[field], "unknown"):
            raise ValueError(f"temporal metadata conflicts with snapshot: {field}")
    for field in result:
        if field in declared:
            value = declared[field]
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"invalid temporal metadata: {field}")
            result[field] = value
    for field in ("observation_period_start", "observation_period_end", "historical_version_date"):
        if result[field] != "unknown":
            if date.fromisoformat(result[field]).isoformat() != result[field]:
                raise ValueError(f"invalid temporal date: {field}")
    if result["release_timestamp"] != "unknown":
        released = datetime.fromisoformat(result["release_timestamp"])
        if released.tzinfo is None:
            raise ValueError("release_timestamp requires an explicit timezone")
    return result


def check_series(series: list[dict] | None, dataset_type: str) -> list[str]:
    """Quality findings for one series; an empty list means the series passed its own rules."""
    if dataset_type not in DATASET_TYPES:
        return [f"unknown dataset type {dataset_type!r}"]
    findings = []
    if dataset_type in {"CORPORATE_ACTION", "FUTURES_SETTLEMENT_DAY"}:
        return findings
    try:
        validate_window(series or [], dataset_type)
    except (ValueError, KeyError, TypeError) as exc:
        return [f"{type(exc).__name__}: {exc}"]
    fields = DATASET_TYPES[dataset_type][0]
    if "value" in fields:
        flat = [row.get("value") for row in series]
        longest = run = 0
        for previous, current in zip(flat, flat[1:]):
            run = run + 1 if current == previous else 0
            longest = max(longest, run)
        if longest:
            findings.append(f"{longest + 1} consecutive identical values (staleness unverified)")
        if any(row.get("volume") for row in series):
            findings.append("volume column present on a non-traded series; ignored")
    return findings


def declared_of(manifest: dict) -> dict:
    """The data contract a snapshot claims: what it is, in what name, and how it was collected."""
    return {"symbol": manifest.get("symbol"), "dataset_type": manifest.get("dataset_type"),
            "adjustment": manifest.get("adjustment"), "provider": manifest.get("provider"),
            "frequency": frequency_of(manifest),
            "permission_reference": ((manifest.get("data_access_consent") or {}).get("document") or {})
            .get("license_or_permission_reference"),
            "redistribution": ((manifest.get("data_access_consent") or {}).get("document") or {})
            .get("redistribution")}
