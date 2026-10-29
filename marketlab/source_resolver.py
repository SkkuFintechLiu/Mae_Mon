"""One resolver for "which source can serve this request": discovery returns registered
adapters, not a fallback chain.

A network fallback says "this source failed, try another". That answers the wrong question
for this project: a second endpoint that answers with the same web-relay prices is not a
second source, and a source that answers without a written-use basis cannot be used for
performance. So resolution ranks candidates by what the local evidence already says about
them — lifecycle state, upstream lineage, permission basis, coverage — and returns every
candidate with its verdict instead of silently picking the next one that answers.

Lineage is recorded per adapter as adapter → endpoint function → upstream provider, with an
explicit independence_status. An endpoint is what runs; a provider is what produced the
numbers. Two adapters are only treated as one source when the sharing is *established*
(verified); absence of evidence is reported as unverified and never turned into a claimed
family. Nothing here fetches: it reads manifests and consent already on disk.
"""
from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

from .contracts import DATASET_TYPES, LICENSED_RESEARCH, LIFECYCLE_RANK
from .coverage import scan
from .window_guard import session_difference

LINEAGE_STATUSES = ("verified", "unverified", "unknown")

# Provider that actually produced the numbers, or None when no evidence names one.
# An adapter is a code path; it is never a provider by itself.
UPSTREAM_PROVIDER = {
    "tencent": "tencent",
    "sina": "sina",
    "eastmoney": "eastmoney",
    "akshare.fund_etf_hist_em": "eastmoney",   # reads push2his.eastmoney.com kline
    "akshare.fund_etf_hist_sina": "sina",      # separate adapter; recorded, not asserted
    "exchange": "venue",
    "worldbank": "worldbank",
    "fred": "fred",
    "archive": None,
}

# Whether sharing between an adapter and the rest is *established*, not assumed.
# Conservative rule: an adapter is only "verified" when its provider is established AND the
# operator declared it as same-lineage evidence; otherwise it stays unverified and cannot pass
# an independence check. Never the other way around: unverified is not a claim of sameness.
def lineage(adapter: str, provider: str | None, *, established: bool = False) -> dict:
    """The recorded adapter → endpoint → provider chain with its evidence status."""
    if provider is None:
        status = "unknown"
    elif established:
        status = "verified"
    else:
        status = "unverified"
    if status not in LINEAGE_STATUSES:
        raise ValueError(f"unknown lineage status: {status}")
    return {"adapter": adapter, "upstream_provider": provider,
            "independence_status": status,
            "claim": ("shares its upstream with other adapters" if status == "verified"
                      else "not established to be independent" if status == "unverified"
                      else "no provider evidence recorded")}


# Which adapter classes a request may be served by. This is a registry of what exists,
# not an order: order comes from the evidence, per request.
ADAPTERS = {
    "tencent": {"endpoint": "fqkline_get", "dataset_types": ("ETF_OHLCV", "EQUITY_OHLCV", "EQUITY_INDEX"),
                "markets": ("sh", "sz"), "credential": None,
                "fetch": "marketlab.data.download"},
    "sina": {"endpoint": "CN_MarketDataService.getKLineData", "dataset_types": ("ETF_OHLCV", "EQUITY_OHLCV"),
             "markets": ("sh", "sz"), "credential": None,
             "fetch": "marketlab.sources_ext.fetch_sina"},
    "eastmoney": {"endpoint": "qt/stock/kline/get", "dataset_types": ("ETF_OHLCV", "EQUITY_OHLCV"),
                  "markets": ("sh", "sz"), "credential": None,
                  "fetch": "not implemented: no adapter written"},
    "akshare.fund_etf_hist_em": {"endpoint": "fund_etf_hist_em",
                                 "dataset_types": ("ETF_OHLCV", "EQUITY_OHLCV"),
                                 "markets": ("sh", "sz"), "credential": None,
                                 "fetch": "marketlab.sources.download",
                                 "note": "需要钉版本并复核上游源码后才可运行"},
    "akshare.fund_etf_hist_sina": {"endpoint": "fund_etf_hist_sina",
                                   "dataset_types": ("ETF_OHLCV",),
                                   "markets": ("sh", "sz"), "credential": None,
                                   "fetch": "not implemented: adapter not written; upstream recorded only"},
    "exchange": {"endpoint": "daily statistics", "dataset_types": ("FUTURES_SETTLEMENT_DAY",),
                 "markets": ("cffex", "shfe", "czce"), "credential": None,
                 "fetch": "marketlab.exchange_days.walk"},
    "fred": {"endpoint": "fred/series/observations", "dataset_types": ("MACRO_OBSERVATION", "INTEREST_RATE_YIELD"),
             "markets": ("us", "global"), "credential": "FRED_API_KEY",
             "fetch": "marketlab.fred_source.fetch_series"},
    "worldbank": {"endpoint": "Indicators API", "dataset_types": ("MACRO_OBSERVATION",), "markets": ("global",),
                  "credential": None, "fetch": "marketlab.sources_ext.fetch_worldbank_facts"},
    "archive": {"endpoint": "local CSV", "dataset_types": ("EQUITY_OHLCV", "EQUITY_OHLCV_QFQ", "EQUITY_INDEX"),
                "markets": ("local",), "credential": None,
                "fetch": "marketlab.archive_source.import_archive"},
}

# Adapters whose sharing with the Eastmoney quote chain is established by source inspection
# (their code requests that host directly). Kept separate from ADAPTERS so the evidence is
# one list a reader can check, not a property smeared across the registry.
ESTABLISHED_SAME_LINEAGE = {"akshare.fund_etf_hist_em": "reads push2his.eastmoney.com directly"}


def discover(*, dataset_type: str | None = None, market: str | None = None) -> list[dict]:
    """Adapters that could serve a request, each with its recorded lineage."""
    if dataset_type is not None and dataset_type not in DATASET_TYPES:
        raise ValueError(f"unknown dataset type: {dataset_type}")
    found = []
    for name, adapter in sorted(ADAPTERS.items()):
        if dataset_type is not None and dataset_type not in adapter["dataset_types"]:
            continue
        if market is not None and market not in adapter["markets"]:
            continue
        record = lineage(name, UPSTREAM_PROVIDER[name], established=name in ESTABLISHED_SAME_LINEAGE)
        found.append({"source": name, "endpoint": adapter["endpoint"],
                      "upstream_provider": record["upstream_provider"],
                      "independence_status": record["independence_status"],
                      "dataset_types": list(adapter["dataset_types"]),
                      "markets": list(adapter["markets"]),
                      "requires_credential": adapter["credential"],
                      "fetch": adapter["fetch"]})
    return found


def _symbol_market(symbol: str) -> str | None:
    """Market the symbol belongs to, or None when it does not name one (then filter by type only)."""
    if symbol.startswith(("sh", "sz")):
        return symbol[:2]
    if symbol.startswith("fred."):
        return "us"
    if symbol.startswith("wb"):
        return "global"
    return None


def evidence(root: str | Path = "data") -> list[dict]:
    """What the local manifests say about each source already fetched."""
    return [row for row in scan(root) if row["quality"] == "pass"]


def _adapter_of(provider: str) -> str | None:
    """Which registered adapter a manifest's provider string names, if any."""
    lowered = provider.lower()
    for name in ADAPTERS:
        if name.split(".")[0] in lowered:
            return name
    return None


def resolve(symbol: str, *, dataset_type: str, window: tuple[str, str],
            root: str | Path = "data", listing_date: str | None = None) -> dict:
    """Rank candidate sources for one request; every refused candidate keeps its own reason.

    `listing_date` is the caller's claim about when the instrument began trading. Pass it
    only from evidence (an issuer filing, an archived manifest); without it nothing is
    assumed, and a window that starts before a listing is simply reported as unresolved.
    Nothing here fetches: a candidate that was never asked is `upstream_not_probed`.
    """
    start, end = window
    if not start <= end:
        raise ValueError("window start must not be after its end")
    candidates = discover(dataset_type=dataset_type, market=_symbol_market(symbol))
    if not candidates:
        raise ValueError(f"no registered adapter serves {dataset_type} for {symbol}")
    fetched = evidence(root)
    dates = {row["path"]: _stored_dates(row["path"]) for row in fetched}
    effective = _listing(symbol, window, root, listing_date)
    report = []
    for candidate in candidates:
        name = candidate["source"]
        held = [row for row in fetched
                if row["symbol"] == symbol and _adapter_of(row["provider"] or "") == name]
        # Lifetimes are ordered ranks: CROSS_VERIFIED and PERFORMANCE_ELIGIBLE also carry a
        # licence. A higher rank never substitutes for the per-use checks below it.
        granted = [row for row in held
                   if LIFECYCLE_RANK[row["lifecycle"]] >= LIFECYCLE_RANK[LICENSED_RESEARCH]]
        lifecycle = max((row["lifecycle"] for row in held), key=LIFECYCLE_RANK.get, default="DISCOVERED")
        refusals = [row for row in _records(symbol, root, REFUSALS_FILE, candidate["upstream_provider"])
                if row.get("http_status")]
        empties = [row for row in _records(symbol, root, EMPTY_WINDOWS_FILE, candidate["upstream_provider"])
                   if row.get("window", ["", ""])[1] >= start and row.get("window", ["", ""])[0] <= end]
        permission_reason = None
        if candidate["requires_credential"] and not granted:
            permission_reason = f"requires {candidate['requires_credential']}"
        elif held and not granted:
            permission_reason = f"local evidence is only {lifecycle}"
        diagnosis = _diagnose(candidate, granted=granted, held=held, dates=dates, window=window,
                              effective=effective,
                              refusals=refusals, empties=empties, permission_reason=permission_reason)
        usable = not diagnosis["reasons"] or diagnosis["reasons"] == ["independence_unverified"]
        spans = [span for span in (_span(row, window) for row in granted) if span]
        covers = bool(spans) and min(s[0] for s in spans) <= effective["effective_start"] and \
            max(s[1] for s in spans) >= end
        report.append({**candidate, "lifecycle": lifecycle, "covers_window": covers,
                       "snapshots": [row["path"] for row in granted],
                       "usable": usable,
                       "refusal": None if usable else _refusal_text(
                           diagnosis["reasons"], candidate, lifecycle),
                       **diagnosis})
    usable = [row for row in report if row["usable"]]
    providers = {row["upstream_provider"] for row in usable}
    # An independence check passes only on established sharing being absent; one provider, or
    # any provider that is merely unverified, is not evidence of two independent sources.
    established = [row["source"] for row in usable if row["independence_status"] == "verified"]
    verdict = _request_verdict(symbol, dataset_type, window, effective, report)
    return {
        "symbol": symbol, "dataset_type": dataset_type, "window": [start, end],
        "checked_on": date.today().isoformat(),
        "listing_date": effective["listing_date"],
        "listing_source": effective["listing_source"],
        "pre_listing_window": effective["pre_listing_window"],
        "effective_start": effective["effective_start"],
        "effective_window": effective["effective_window"],
        **verdict,
        "ranked": sorted(report, key=lambda row: (not row["usable"], row["source"])),
        "usable_sources": [row["source"] for row in usable],
        "usable_upstream_providers": sorted(p for p in providers if p),
        "established_same_lineage": established,
        # Resolution answers "may this be read", never "is this a second independent source".
        "independent_cross_check_available": len(providers) > 1 and not established,
        "independence_verdict": ("no verified independent sources" if len(providers) < 2
                                 else "recorded providers differ but lineage is not verified"),
        "note": "usable 只表示本地证据允许读取；独立性未证实即不通过验收，但也不据此宣称已证明同源。",
        "calendar_note": verdict["note"],
    }

# --- coverage diagnosis ---------------------------------------------------------------
# "No local snapshot covers the window" is one sentence for seven different facts. Each gap
# below keeps its own reason because each has a different next action, and because
# "we never asked the upstream" must never be reported as "the data is not there".

GAP_REASONS = ("pre_listing", "local_partial_coverage", "upstream_not_probed",
               "empty_result", "access_blocked", "unpermitted", "independence_unverified",
               "credential_required", "not_implemented")

# Snapshots may record what an upstream already answered for this symbol — a window it
# served empty, or an HTTP refusal. Read from disk only: diagnosis never fetches.
EMPTY_WINDOWS_FILE = "empty_windows.json"
REFUSALS_FILE = "access_refusals.json"

# A caller passes one of these so the window split is their claim, not an invented date.
LISTING_SOURCES = ("caller", "archived manifest")


def _records(symbol: str, root: str | Path, filename: str, provider: str | None = None) -> list[dict]:
    """Records about this symbol: one manifest object, or a list of adapter records."""
    found = []
    for path in sorted(Path(root).rglob(filename)):
        try:
            rows = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(rows, dict):
            rows = [rows]
        for row in rows if isinstance(rows, list) else []:
            if row.get("symbol") != symbol:
                continue
            if provider is not None and row.get("provider") != provider:
                continue
            found.append({**row, "path": str(path.parent)})
    return found


def _listing(symbol: str, window: tuple[str, str], root: str | Path,
             listing_date: str | None) -> dict:
    """Split the request at the listing date; an unknown listing date stays unknown."""
    start, end = window
    record = {"listing_date": listing_date, "listing_source": "caller" if listing_date else "unknown"}
    if listing_date is None:
        local = _records(symbol, root, "manifest.json")
        stated = [row for row in local if row.get("listing_date")]
        if stated:
            record = {"listing_date": stated[0]["listing_date"], "listing_source": "archived manifest"}
        else:
            return {**record, "pre_listing_window": None, "effective_start": start,
                    "effective_window": [start, end]}
    listed = record["listing_date"]
    if listed not in LISTING_SOURCES and not isinstance(listed, str):
        raise ValueError(f"listing_date must be an ISO date, got {listed!r}")
    date.fromisoformat(listed)
    pre = [start, (date.fromisoformat(listed) - timedelta(days=1)).isoformat()] if start < listed else None
    effective_start = max(start, listed)
    return {**record, "pre_listing_window": pre, "effective_start": effective_start,
            "effective_window": [effective_start, end] if effective_start <= end else None}


def _stored_dates(path: str) -> list[dict]:
    """Session dates a snapshot actually holds, read from bars.json; empty when unreadable."""
    try:
        bars = json.loads((Path(path) / "bars.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    return [{"date": bar["date"]} for bar in bars if isinstance(bar, dict) and bar.get("date")]


def _span(row: dict, window: tuple[str, str]) -> list | None:
    """Where a snapshot's dates sit inside the window; None when it misses the window."""
    start, end = window
    first, last = row.get("first_date"), row.get("last_date")
    if not first or not last or last < start or first > end:
        return None
    return [max(first, start), min(last, end)]


def _candidate_sessions(row: dict, window: tuple[str, str], held: list[dict]) -> list[str]:
    """Weekdays this snapshot should account for, minus the holidays it declares.

    window_guard supplies the day-set arithmetic and the missing/extra split; the session
    count is never asserted because no exchange calendar is on hand.
    """
    span = _span(row, window)
    if span is None:
        return []
    difference = session_difference(held, window=(span[0], span[1]))
    stored = {bar["date"] for bar in held}
    holidays = set(row.get("holidays") or [])
    candidates = stored | set(difference["missing_sessions"])
    return sorted(day for day in candidates if day not in holidays)


def _diagnose(candidate: dict, *, granted: list[dict], held: list[dict], dates: dict,
              window: tuple[str, str],
              effective: dict, refusals: list[dict], empties: list[dict],
              permission_reason: str | None) -> dict:
    """Every reason a candidate cannot serve the request, and the one action that unblocks it.

    Reasons are ordered by what actually blocks: a missing adapter or credential cannot be
    worked around by consent, and a permission gap outranks "we never asked".
    """
    start, end = window
    reasons: list[str] = []
    missing_windows: list[list] = []
    if candidate["fetch"].startswith("not implemented"):
        reasons.append("not_implemented")
    if candidate["requires_credential"]:
        reasons.append("credential_required")
    if granted:
        # Coverage is what the snapshots reach, not what was asked for. Missing days before
        # the listing date are not a gap, so the near end is measured against it.
        wanted = (effective["effective_window"] or window)[0]
        reached = [span for span in (_span(row, window) for row in granted) if span]
        far, near = max(span[1] for span in reached), min(span[0] for span in reached)
        if far < end:
            missing_windows.append([far, end])
        if near > wanted:
            missing_windows.append([wanted, near])
        if missing_windows:
            reasons.append("local_partial_coverage")
    elif effective["pre_listing_window"] == [start, end]:
        reasons.append("pre_listing")
    elif refusals:
        reasons.append("access_blocked")
    elif empties:
        reasons.append("empty_result")
    elif permission_reason:
        reasons.append("unpermitted")
    else:
        reasons.append("upstream_not_probed")
    # A successful read is still not an independence pass.
    if candidate["independence_status"] != "verified":
        reasons.append("independence_unverified")

    actions = [("local_partial_coverage", "FETCH_MISSING_WINDOW"),
               ("unpermitted", "REQUEST_CONSENT"),
               ("credential_required", "FIX_ADAPTER_OR_CREDENTIAL"),
               ("not_implemented", "FIX_ADAPTER_OR_CREDENTIAL"),
               ("access_blocked", "ESCALATE_PROVIDER"),
               ("empty_result", "CHECK_PROVIDER_HISTORY"),
               ("upstream_not_probed", "PROBE_UPSTREAM_UNDER_PERMISSION")]
    next_action = "NONE"
    if "pre_listing" not in reasons:
        next_action = next((action for reason, action in actions if reason in reasons), "NONE")

    # Premise days come from whatever is on disk, so a pending snapshot still shows what was
    # actually received; the licence gate decides usability, not the calendar.
    present = granted or [row for row in held if row["quality"] == "pass"]
    candidate_sessions = sorted({day for row in present
                                 for day in _candidate_sessions(row, window, dates.get(row["path"], []))})
    return {"reasons": reasons, "missing_windows": missing_windows,
            "candidate_sessions": candidate_sessions,
            "missing_sessions": [], "missing_sessions_verified": False,
            "next_action": next_action}


def _refusal_text(reasons: list[str], candidate: dict, lifecycle: str) -> str:
    """The machine reason plus the detail a reader needs; never a bare code."""
    detail = {"credential_required": f"requires {candidate['requires_credential']}",
              "not_implemented": candidate["fetch"],
              "unpermitted": f"local evidence is only {lifecycle}",
              "pre_listing": "window ends before the listing date"}.get(reasons[0] or "")
    return f"{reasons[0]}: {detail}" if detail else (reasons[0] if reasons else "unknown")


def _request_verdict(symbol: str, dataset_type: str, window: tuple[str, str], effective: dict,
                     report: list[dict]) -> dict:
    """One summary for the request, aggregated from the per-candidate reasons."""
    start, end = window
    covered = [row for row in report if row["usable"]]
    reasons = sorted({reason for row in report for reason in row["reasons"]})
    checked = sorted({day for row in report for day in row["candidate_sessions"]})
    if covered:
        status = "COVERED"
    elif effective["effective_window"] is None:
        status = "PRE_LISTING_ONLY"
    elif reasons[:1] == ["pre_listing"]:
        status = "PRE_LISTING_ONLY"
    elif "local_partial_coverage" in reasons:
        status = "PARTIAL_COVERAGE"
    elif "upstream_not_probed" in reasons or "unpermitted" in reasons:
        status = "COVERAGE_UNKNOWN"
    else:
        status = "NOT_COVERED"
    if covered:
        next_action = "NONE"
    elif status == "PRE_LISTING_ONLY":
        next_action = "NONE"
    elif "local_partial_coverage" in reasons:
        next_action = "FETCH_MISSING_WINDOW"
    elif "unpermitted" in reasons:
        next_action = "REQUEST_CONSENT"
    elif "access_blocked" in reasons:
        next_action = "ESCALATE_PROVIDER"
    elif "empty_result" in reasons:
        next_action = "CHECK_PROVIDER_HISTORY"
    elif "credential_required" in reasons or "not_implemented" in reasons:
        next_action = "FIX_ADAPTER_OR_CREDENTIAL"
    else:
        next_action = "PROBE_UPSTREAM_UNDER_PERMISSION"
    return {"coverage_status": status, "reasons": reasons, "next_action": next_action,
            "candidate_sessions": checked,
            # No exchange calendar is on hand, so the set of real sessions is unknown; the
            # weekdays above are candidates to check, not a confirmed shortfall.
            "calendar_source": "none",
            "missing_sessions": [], "missing_sessions_verified": False,
            "note": "无交易所日历：candidate_sessions 只是待核对的工作日，不是已确认的缺失交易日。"}
