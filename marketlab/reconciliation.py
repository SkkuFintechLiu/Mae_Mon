"""Second price source: explicit source records, coverage and cross-source comparison.

Neither the code license nor a public endpoint grants data rights, so a comparison is
recorded rather than presumed: each source carries the consent scope it was taken under,
an unpermitted source only ever yields a difference report, never a performance claim.
"""
from __future__ import annotations

from datetime import date
import hashlib
import json
from pathlib import Path

from .data import read_snapshot_manifest

KINDS = {"venue_authorised": "venue", "provider_licensed": "provider",
         "public_web_endpoint": "web", "exchange_archive": "venue"}
# Distinct upstreams are not necessarily independent: free web endpoints often relay one feed.
RELAY_GROUPS = {"web": "public_web_aggregator"}


def _day(value) -> date:
    if not isinstance(value, str):
        raise ValueError("invalid date in comparison input")
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        raise ValueError("invalid date in comparison input") from None
    if parsed.isoformat() != value:
        raise ValueError("dates must be ISO YYYY-MM-DD")
    return parsed


def evaluate_coverage(comparison: dict, window: dict, symbol: str) -> dict:
    """Record which declared sources actually cover the window; unlisted does not mean absent."""
    if not isinstance(window, dict):
        raise ValueError("comparison needs a requested window")
    first, last = _day(window.get("start")), _day(window.get("end"))
    if first > last or not isinstance(symbol, str) or not symbol:
        raise ValueError("comparison window and symbol are required")
    sources = comparison.get("sources") if isinstance(comparison, dict) else None
    if not isinstance(sources, list) or not sources:
        raise ValueError("comparison needs an explicit source list")
    rows, names, groups = [], set(), {}
    for source in sources:
        if not isinstance(source, dict):
            raise ValueError("comparison source must be a dict")
        name, kind, provider = source.get("name"), source.get("kind"), source.get("provider")
        if not isinstance(name, str) or not name.strip() or name in names:
            raise ValueError("comparison source name must be unique and nonempty")
        if kind not in KINDS:
            raise ValueError("comparison source kind is not recognised")
        if not isinstance(provider, str) or not provider.strip():
            raise ValueError("comparison source provider must be nonempty")
        if source.get("symbol") != symbol:
            raise ValueError("comparison source symbol mismatch")
        # Free web endpoints are grouped as one relay family; licensed providers by name.
        group = RELAY_GROUPS.get(KINDS[kind], provider.strip().lower())
        groups.setdefault(group, []).append(name)
        names.add(name)
        rows.append({"name": name, "kind": kind, "provider": provider, "group": group,
                     "permitted": source.get("permitted") is True,
                     "first_date": source.get("first_date"), "last_date": source.get("last_date"),
                     "covers_window": _covers(source, first, last, symbol)})
    shared = sorted(group for group, members in groups.items() if len(members) > 1)
    covered = [row for row in rows if row["covers_window"]]
    distinct = {row["group"] for row in covered}
    eligible = any(row["permitted"] for row in covered)
    return {"symbol": symbol, "window": {"start": first.isoformat(), "end": last.isoformat()},
            "sources": rows, "covered_sources": len(covered),
            "distinct_covered_origins": len(distinct),
            "shared_origin_groups": shared,
            "performance_eligible": eligible,
            "performance_basis": ("licensed_source_covers_window" if eligible else
                                 "no_permitted_source_covers_window"),
            "note": "非上市来源不代表不存在；共享同一上游或同一供应商不构成独立核对。"}


def snapshot_declaration(primary: str | Path, secondary: str | Path, *, primary_permitted: bool = False,
                         secondary_permitted: bool = False) -> dict:
    """Declare two archived local snapshots for comparison; the caller still owns the permits."""
    declared = []
    for label, directory, permitted in (("primary", primary, primary_permitted),
                                        ("secondary", secondary, secondary_permitted)):
        manifest = read_snapshot_manifest(directory)
        declared.append({"name": label, "kind": "public_web_endpoint", "provider": manifest["provider"],
                         "symbol": manifest["symbol"], "first_date": manifest["first_date"],
                         "last_date": manifest["last_date"], "bars_sha256": manifest["bars_sha256"],
                         "permitted": bool(permitted)})
    return {"sources": declared}


def bar_digest(bars: list[dict]) -> str:
    """Hash of the normalised bars a comparison actually used."""
    body = json.dumps([[bar["date"], bar["open"], bar["high"], bar["low"], bar["close"]]
                       for bar in bars], separators=(",", ":"))
    return hashlib.sha256(body.encode()).hexdigest()


def _covers(source: dict, first, last, symbol: str) -> bool:
    try:
        return (source.get("symbol") == symbol and bool(source.get("bars_sha256"))
                and _day(source.get("first_date")) <= first and _day(source.get("last_date")) >= last)
    except ValueError:
        return False


def compare(primary: list[dict], secondary: list[dict], *, window: dict) -> dict:
    """Compare two bar lists on shared dates; never merges prices or fills gaps."""
    if not isinstance(window, dict):
        raise ValueError("comparison needs a requested window")
    first, last = _day(window.get("start")), _day(window.get("end"))
    if not primary or not secondary:
        raise ValueError("both price sources are required for a comparison")

    def index(bars, label):
        rows = {}
        for bar in bars:
            day = _day(bar.get("date"))
            if day in rows:
                raise ValueError(f"duplicate date in {label}")
            if first <= day <= last:
                rows[day] = bar
        return rows

    left, right = index(primary, "primary"), index(secondary, "secondary")
    shared = sorted(set(left) & set(right))
    if not shared:
        raise ValueError("price sources share no dates in the window")
    missing_left = sorted(set(right) - set(left))
    missing_right = sorted(set(left) - set(right))
    differences = []
    for day in shared:
        for field in ("open", "high", "low", "close"):
            a, b = left[day].get(field), right[day].get(field)
            if not isinstance(a, (int, float)) or not isinstance(b, (int, float)):
                raise ValueError("price fields must be numeric for comparison")
            if a != b:
                differences.append({"date": day.isoformat(), "field": field,
                                    "primary": a, "secondary": b,
                                    "relative": round((b - a) / a, 8) if a else None})
    return {
        "window": {"start": first.isoformat(), "end": last.isoformat()},
        "shared_dates": len(shared), "missing_in_secondary": [d.isoformat() for d in missing_right],
        "missing_in_primary": [d.isoformat() for d in missing_left],
        "differences": differences[:500],
        "difference_count": len(differences),
        "prices_merged": False,
        "note": "只报告差异：不合并价格、不填补缺失交易日；有差异时由人工判定依据。",
    }
