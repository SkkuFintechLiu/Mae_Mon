"""FRED/ALFRED collection: pinned series, vintage requests, and raw payloads kept verbatim.

The API needs a registered key, and the account pages sit behind a multi-factor challenge
the collector cannot pass, so the key must be supplied by the operator. Nothing here
invents a series, and a key is never written into a snapshot or a manifest.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .contracts import frequency_of, temporal_metadata
from .data_authorization import DEFAULT_CONSENT_PATH, check_data_access, consent_record, read_consent

PROVIDER = "Federal Reserve Bank of St. Louis FRED/ALFRED API"
ENDPOINT = "https://api.stlouisfed.org/fred/series/observations"
# Pinned so a run cannot silently switch to a different vintage mechanism.
PARAMETERS = {"file_type": "json", "output_type": "1", "sort_order": "asc", "limit": "100000"}


class CredentialRequired(RuntimeError):
    """No usable FRED key: the operator must register one; recording that state is not a dataset."""


def series_url(series_id: str, start: str, end: str, *, realtime_start: str | None = None,
               realtime_end: str | None = None) -> str:
    """Build the documented request URL without the key, so it can be recorded and reviewed."""
    if not (series_id.isalnum() and series_id.upper() == series_id):
        raise ValueError("fred series id must be upper-case alphanumeric")
    query = {"series_id": series_id, "observation_start": start, "observation_end": end, **PARAMETERS}
    if realtime_start:
        query["realtime_start"] = realtime_start
        query["realtime_end"] = realtime_end or realtime_start
    return f"{ENDPOINT}?{urlencode(query)}"


def parse_observations(raw: bytes) -> list[dict]:
    """One ALFRED observation set: a missing value is preserved as None, never filled."""
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ValueError("fred payload is not UTF-8 JSON") from exc
    rows = payload.get("observations") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        raise ValueError("fred payload lacks an observations list")
    out = []
    for row in rows:
        if not isinstance(row, dict) or "date" not in row or "value" not in row:
            raise ValueError("fred observation is missing date or value")
        value = row["value"]
        if value == ".":
            numeric = None
        else:
            try:
                numeric = float(value)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"fred value is not numeric: {value!r}") from exc
        out.append({"date": row["date"], "value": numeric,
                    "realtime_start": row.get("realtime_start"), "realtime_end": row.get("realtime_end")})
    if out and any(earlier["date"] >= later["date"] for earlier, later in zip(out, out[1:])):
        raise ValueError("fred observations are not in ascending date order")
    return out


def fetch_series(series_id: str, start: str, end: str, output: str | Path, *, api_key: str,
                 realtime_start: str | None = None,
                 realtime_end: str | None = None,
                 consent_path: str | Path = DEFAULT_CONSENT_PATH) -> dict:
    """Collect one series (optionally one vintage) and archive the raw payload and its hash."""
    if not api_key or not api_key.strip():
        raise CredentialRequired("FRED requires a registered api key; supply one out of band")
    consent_bytes, consent = read_consent(consent_path)
    symbol = f"fred.{series_id}"
    check_data_access(consent, PROVIDER, symbol, start, end)
    url = series_url(series_id, start, end, realtime_start=realtime_start, realtime_end=realtime_end)
    request = Request(f"{url}&api_key={api_key}", headers={"User-Agent": "MarketLab/0.4 research"})
    try:
        with urlopen(request, timeout=60) as response:
            raw = response.read(32_000_000)
    except HTTPError as error:
        body = error.read()[:400].decode("utf-8", "replace")
        if error.code == 400 and "api_key" in body:
            raise CredentialRequired("FRED rejected the api key; register one and retry") from error
        raise ValueError(f"fred request failed: HTTP {error.code} {body}") from error
    observations = parse_observations(raw)
    destination = Path(output)
    if (destination / "manifest.json").exists():
        raise FileExistsError("snapshot already exists; use a new output directory")
    body = json.dumps(observations, ensure_ascii=False, sort_keys=True, indent=1).encode()
    manifest = {
        "symbol": symbol, "provider": PROVIDER, "dataset_type": "MACRO_OBSERVATION",
        "adapter": "fred.series.observations.v1", "series_id": series_id,
        "retrieved_at": datetime.now(timezone.utc).isoformat(), "adjustment": "not_applicable",
        "requested_start": start, "requested_end": end,
        "realtime_start": realtime_start, "realtime_end": realtime_end,
        "first_date": observations[0]["date"] if observations else None,
        "last_date": observations[-1]["date"] if observations else None,
        "rows": len(observations),
        "missing_values": sum(1 for row in observations if row["value"] is None),
        "bars_sha256": hashlib.sha256(body).hexdigest(),
        "data_access_consent": consent_record(consent_bytes, consent),
        "sources": [{"url": url, "file": "fred-payload.json",
                     "sha256": hashlib.sha256(raw).hexdigest(), "rows": len(observations),
                     "real_upstream": "api.stlouisfed.org"}],
        "units": {"value": "series units as published; '.' recorded as null, never filled",
                  "date": "observation period as published"},
        "limitations": ["FRED series may carry third-party copyright; series-level rights unverified",
                        "单个 vintage 只代表该版本；跨版本修订需按 realtime 逐一采集",
                        "未使用任何重采样或填补；缺失值保持 null"],
    }
    manifest["frequency"] = frequency_of(manifest)
    manifest["temporal_metadata"] = temporal_metadata(manifest)
    destination.mkdir(parents=True, exist_ok=True)
    (destination / "fred-payload.json").write_bytes(raw)
    (destination / "bars.json").write_bytes(body)
    (destination / "data_access_consent.json").write_bytes(consent_bytes)
    (destination / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
                                               encoding="utf-8")
    return manifest
