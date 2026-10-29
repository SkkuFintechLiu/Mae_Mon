"""Build a data coverage matrix from archived bytes: what each series is, and how far it got.

Quality checks the series against its own meaning (OHLC rules do not apply to a yield),
and the lifecycle state is the lowest of what was declared, fetched, checked and licensed.
An edited snapshot is reported as a quality failure, never as coverage.
"""
from __future__ import annotations

import hashlib
import json
from datetime import date
from pathlib import Path

from . import contracts
from .data import validate_bars

ROOTS = ("data",)
REQUIRED_MANIFEST = ("symbol", "provider", "first_date", "last_date", "rows", "bars_sha256")
VALUE_TYPES = {"MACRO_OBSERVATION", "INTEREST_RATE_YIELD", "FX_QUOTE", "FIXING"}


def _gap_days(bars: list[dict]) -> int:
    """Count calendar days inside the covered window that hold no session."""
    first, last = date.fromisoformat(bars[0]["date"]), date.fromisoformat(bars[-1]["date"])
    return (last - first).days + 1 - len(bars)


def _verify(directory: Path, dataset_type: str | None) -> tuple[dict | None, str | None, list[dict] | None]:
    """Return (manifest, failure, bars) after re-reading the archived bytes."""
    try:
        manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None, "manifest unreadable", None
    missing = [key for key in REQUIRED_MANIFEST if key not in manifest]
    if missing:
        return None, f"manifest missing {','.join(missing)}", None
    try:
        body = (directory / "bars.json").read_bytes()
    except OSError:
        return None, "bars.json unreadable", None
    if hashlib.sha256(body).hexdigest() != manifest["bars_sha256"]:
        return None, "bars hash mismatch", None
    try:
        bars = json.loads(body)
    except json.JSONDecodeError as exc:
        return None, f"bars invalid: {exc}", None
    try:
        contracts.frequency_of(manifest)
        if dataset_type == "MACRO_OBSERVATION":
            contracts.temporal_metadata(manifest)
        if dataset_type in VALUE_TYPES:
            contracts.validate_window(bars, dataset_type)
        elif dataset_type in {"FUTURES_SETTLEMENT", "FUTURES_SETTLEMENT_DAY"}:
            _validate_settlement_rows(bars)
        else:
            validate_bars(bars)
    except (KeyError, TypeError, ValueError) as exc:
        return None, f"bars invalid: {exc}", None
    if (len(bars) != manifest["rows"] or bars[0]["date"] != manifest["first_date"]
            or bars[-1]["date"] != manifest["last_date"]):
        return None, "manifest disagrees with bars", None
    for source in manifest.get("sources", []):
        try:
            raw = (directory / source["file"]).read_bytes()
        except (OSError, KeyError):
            return None, "raw source file missing", None
        if hashlib.sha256(raw).hexdigest() != source.get("sha256"):
            return None, f"raw source hash mismatch: {source.get('file')}", None
    return manifest, None, bars


def _validate_settlement_rows(bars: list[dict]) -> None:
    """Settlement rows carry no OHLC; they must have a contract, a date, volume and position."""
    if not bars:
        raise ValueError("empty settlement day")
    for row in bars:
        if not str(row.get("contract")) or not str(row.get("product")):
            raise ValueError("settlement row lacks a contract or product")
        date.fromisoformat(row["date"])
        if float(row.get("volume", -1)) < 0 or float(row.get("openinterest", -1)) < 0:
            raise ValueError("negative volume or open interest")


def describe(directory: Path) -> dict:
    """Describe one snapshot. Nothing here trusts the manifest alone."""
    try:
        declared = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        declared = {}
    failure = None
    try:
        dataset_type = declared.get("dataset_type") or contracts.dataset_type_for(
            declared.get("symbol", ""), declared.get("adjustment"))
    except (ValueError, AttributeError) as exc:
        dataset_type, failure = None, str(exc)
    row = {"path": str(directory), "symbol": declared.get("symbol"),
           "provider": declared.get("provider"), "dataset_type": dataset_type,
           "first_date": None, "last_date": None, "rows": 0, "frequency": None,
           "adjustment": declared.get("adjustment"), "quality": "fail",
           "quality_findings": [], "lifecycle": contracts.DISCOVERED,
           "declared_lifecycle": declared.get("declared_lifecycle") or contracts.DISCOVERED,
           "bars_sha256": None, "downloaded_at": None, "fields": [], "gap_days": None,
           "consent_status": "not_recorded", "consent_scope": None,
           "permission_reference": None, "redistribution": None,
           "independence": _independence(declared.get("provider") or ""),
           "cross_verification": None,
           # Declared non-trading days, so a caller can tell a holiday from a missing session.
           "holidays": list(declared.get("holidays") or [])}
    manifest, failure, bars = (None, failure, None) if failure else _verify(directory, dataset_type)
    if manifest:
        row.update({"symbol": manifest["symbol"], "provider": manifest["provider"],
                    "first_date": manifest["first_date"], "last_date": manifest["last_date"],
                    "rows": manifest["rows"], "adjustment": manifest.get("adjustment"),
                    "frequency": contracts.frequency_of(manifest),
                    "quality": "pass", "bars_sha256": manifest["bars_sha256"],
                    "downloaded_at": manifest.get("retrieved_at"),
                    "fields": sorted(bars[0]) if bars else [],
                    "gap_days": _gap_days(bars) if bars else None})
        declared_terms = contracts.declared_of(manifest)
        if dataset_type == "MACRO_OBSERVATION":
            row["temporal_metadata"] = contracts.temporal_metadata(manifest)
        row["permission_reference"] = declared_terms["permission_reference"]
        row["redistribution"] = declared_terms["redistribution"]
        row["quality_findings"] = contracts.check_series(bars, dataset_type)
        consent = (manifest.get("data_access_consent") or {}).get("document") or {}
        row["consent_status"] = consent.get("status", "not_recorded")
        row["consent_scope"] = consent.get("provider")
        row["declared_lifecycle"] = manifest.get("declared_lifecycle") or contracts.DISCOVERED
    else:
        row["quality_findings"] = [failure or "unverified"]
    row["independence"] = _cross_verification(manifest or {})
    row["cross_verification"] = (manifest or {}).get("cross_verification")
    row["lifecycle"] = contracts.lifecycle(
        declared=row["declared_lifecycle"], fetched=row["first_date"] is not None,
        quality=row["quality"], permission=_permission(row["consent_status"]),
        independence=row["independence"])
    return row


def _permission(consent_status: str) -> str:
    return {"granted": "granted", "pending": "pending", "deny": "denied"}.get(consent_status, "unknown")


def _independence(provider: str) -> str:
    """Independence means a second source was actually compared; being venue-published is not that."""
    del provider
    return "unverified"


def _cross_verification(manifest: dict) -> str:
    """A snapshot is cross-verified only when its own manifest records a compared second source."""
    record = manifest.get("cross_verification") or {}
    return "verified" if record.get("second_source") and record.get("compared_sessions") else "unverified"


def scan(root: str | Path = "data") -> list[dict]:
    """Describe every snapshot directory found under root, verified against its bytes."""
    rows = []
    for manifest_path in sorted(Path(root).rglob("manifest.json")):
        # Corporate-action and calendar manifests use a different schema and are not price series.
        if any(part in {"issuer", "actions", "calendar"} for part in manifest_path.parts):
            continue
        rows.append(describe(manifest_path.parent))
    return rows


def summary(rows: list[dict]) -> dict:
    passed = [row for row in rows if row["quality"] == "pass"]
    states: dict[str, int] = {}
    for row in rows:
        states[row["lifecycle"]] = states.get(row["lifecycle"], 0) + 1
    return {"snapshots": len(rows), "verified": len(passed),
            "failed": len(rows) - len(passed),
            "rows_total": sum(row["rows"] for row in passed),
            "lifecycle": states,
            "performance_eligible": sum(1 for row in rows
                                        if row["lifecycle"] == contracts.PERFORMANCE_ELIGIBLE),
            "licensed_research": sum(1 for row in rows
                                     if contracts.LIFECYCLE_RANK[row["lifecycle"]]
                                     >= contracts.LIFECYCLE_RANK[contracts.LICENSED_RESEARCH]),
            "dataset_types": sorted({row["dataset_type"] for row in passed if row["dataset_type"]}),
            "providers": sorted({row["provider"] for row in passed if row["provider"]})}
