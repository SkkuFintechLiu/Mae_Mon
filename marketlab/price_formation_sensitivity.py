"""Descriptive corporate-action / calendar sensitivity of the four OHLCV studies A-D.

Recomputes each study's headline statistic from the same loader and observation code as
price_formation_learning under fixed variants (ex-date exclusions, calendar-gap rules). It is
descriptive only: no causal claim, no trading edge, no backtest, no Research Memory or task
queue write. Only the 2019-2021 development window is parsed (the loader enforces it).
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
from datetime import date, timedelta
from pathlib import Path

from . import price_formation_learning as learning
from .data_authorization import read_consent
from .price_formation_learning import WINDOW, _FIELDS, _load, _observe

# Pre-declared before any result was computed or viewed; do not tune after the fact.
RELATIVE_CHANGE_THRESHOLD = 0.10
THRESHOLD_NOTE = ("A variant is flagged if its headline changes sign or its relative change exceeds 10% "
                  "of |baseline| (strict >). Threshold declared before results were computed; it is a "
                  "screening rule, not a significance test. A near-zero baseline makes relative change "
                  "unstable, so read absolute changes alongside.")
EX_VARIANTS = (("ex_date_and_next_session_excluded", 0, 1), ("ex_date_pm1_excluded", 1, 1),
               ("ex_date_pm2_excluded", 2, 2))
CALENDAR_VARIANTS = ("consecutive_weekdays_only", "no_gap_over_1_calendar_day", "no_gap_over_3_calendar_days")
LABELS = (
    "Findings are descriptive sensitivity of daily-bar statistics, not causal evidence and no trading edge.",
    "No certified calendar exists: row adjacency and calendar-gap rules are proxies, not exchange sessions.",
    "Ex-date handling covers archived cash distributions only; archived events inside the window are listed, "
    "and absence of an archived event is not proof that none occurred.",
    "Only 2019-2021 numeric rows were analyzed; whole frozen files were byte-hashed. 2022 remains excluded, "
    "2023 diagnostic and 2024-2025 already revealed and prohibited for new selection.",
    "Missing ex-date rows map to the first later row; no certified exchange-session mapping is claimed.",
    "Undefined or zero-sample variants are unestimable, not evidence that a mechanism is fragile.",
)
DEFAULT_EVENTS = "data/actions/issuer_events.json"


def _in_window(day):
    return isinstance(day, str) and WINDOW[0] <= day <= WINDOW[1]


def ex_dates_in_window(events, symbol):
    return sorted({e["ex_date"] for e in events if e.get("symbol") == symbol
                   and e.get("kind") == "cash_distribution" and _in_window(e.get("ex_date"))})


def non_cash_events_in_window(events, symbol):
    keys = ("registration_date", "ex_date", "processing_date", "effective_next_session")
    return sorted(e["event_id"] for e in events if e.get("symbol") == symbol
                  and e.get("kind") != "cash_distribution" and any(_in_window(e.get(k)) for k in keys))


def mask_around(bars, ex_dates, before, after):
    """Copy of bars with rows within [-before, +after] row positions of each ex_date set to None."""
    masked = list(bars)
    for ex in ex_dates:
        index = next((i for i, b in enumerate(bars) if b is not None and b["date"] >= ex), None)
        if index is None:
            continue
        for i in range(max(0, index - before), min(len(bars), index + after + 1)):
            masked[i] = None
    return masked


def _next_weekday(day):
    nxt = day + timedelta(days=1)
    while nxt.weekday() >= 5:
        nxt += timedelta(days=1)
    return nxt


def break_calendar(bars, rule):
    """Insert a None separator between adjacent rows violating the rule, so no pair/context bridges it."""
    if rule == "consecutive_weekdays_only":
        ok = lambda a, b: _next_weekday(a) == b
    elif rule == "no_gap_over_1_calendar_day":
        ok = lambda a, b: (b - a).days <= 1
    elif rule == "no_gap_over_3_calendar_days":
        ok = lambda a, b: (b - a).days <= 3
    else:
        raise ValueError("unknown calendar rule")
    out = []
    for bar in bars:
        if bar is not None and out and out[-1] is not None and not ok(
                date.fromisoformat(out[-1]["date"]), date.fromisoformat(bar["date"])):
            out.append(None)
        out.append(bar)
    return out


def _headline(task, statistics):
    """Return (headline name, value, secondary dict, detail dict) for study index `task`."""
    if task == 0:
        s = statistics["opening_gap_fraction"]
        return "opening_gap_mean", s["mean"], {"opening_gap_median": s["median"]}, {}
    if task == 1:
        high, low = statistics["at_or_above_1pct"], statistics["below_1pct"]
        detail = {"n_below_1pct": low["count"], "n_at_or_above_1pct": high["count"]}
        if not high["count"] or not low["count"]:
            return "high_minus_low_vol_range_mean", None, {"high_over_low_vol_range_ratio": None}, detail
        return ("high_minus_low_vol_range_mean", high["mean"] - low["mean"],
                {"high_over_low_vol_range_ratio": high["mean"] / low["mean"] if low["mean"] else None}, detail)
    if task == 2:
        return ("volume_vs_abs_fraction_change_pearson",
                statistics["volume_vs_absolute_fraction_change_pearson"],
                {"volume_vs_abs_cny_change_pearson": statistics["volume_vs_absolute_cny_change_pearson"]}, {})
    s = statistics["t_plus_2_vs_t_plus_1_open_fraction"]
    return "t2_vs_t1_open_mean", s["mean"], {"t2_vs_t1_open_median": s["median"]}, {}


def compare(baseline, value):
    """Absolute/relative change plus the pre-declared flag (sign change or >10% relative)."""
    if baseline is None or value is None:
        return {"absolute_change": None, "relative_change": None, "sign_changed": None,
                "exceeds_threshold": None, "undefined": baseline is not value, "flag": baseline is not value}
    absolute = value - baseline
    relative = absolute / abs(baseline) if baseline else None
    sign = baseline * value < 0
    exceeds = abs(relative) > RELATIVE_CHANGE_THRESHOLD if relative is not None else value != 0
    return {"absolute_change": absolute, "relative_change": relative, "sign_changed": sign,
            "exceeds_threshold": exceeds, "undefined": False, "flag": bool(sign or exceeds)}


def study_sensitivity(task, bars, ex_dates):
    """Baseline and variant headline values for one study on one symbol's bars (pure)."""
    def run(variant):
        observed = _observe(variant, task)
        name, value, secondary, detail = _headline(task, observed["statistics"])
        return {"name": name, "headline": value, "secondary": secondary, "detail": detail,
                "n": observed["observation_count"]}
    base = run(bars)
    variants = {}
    for name, before, after in EX_VARIANTS:
        variants[name] = run(mask_around(bars, ex_dates, before, after))
    for rule in CALENDAR_VARIANTS:
        variants[rule] = run(break_calendar(bars, rule))
    for result in variants.values():
        result["dropped"] = base["n"] - result["n"]
        result["change"] = compare(base["headline"], result["headline"])
        result["secondary_change"] = {key: compare(base["secondary"][key], value)
                                      for key, value in result["secondary"].items()}
    flagged = [name for name, result in variants.items() if result["change"]["flag"]]
    return {"baseline": base, "variants": variants, "flagged_variants": flagged, "any_flag": bool(flagged)}


def build_sensitivity(repo, data_root, events_path=None):
    """Run all four studies for both symbols; read-only, nothing persisted."""
    repo, data_root = Path(repo).resolve(), Path(data_root).resolve()
    consent_raw, consent = read_consent(repo / learning.CONSENT)
    if "derived_historical_use" not in consent["permitted_purposes"]:
        raise ValueError("derived historical use is not permitted")
    events_path = Path(events_path) if events_path is not None else repo / DEFAULT_EVENTS
    events_raw = events_path.read_bytes()
    events = json.loads(events_raw)["events"]
    sources = [{"path": str(repo / learning.CONSENT), "sha256": hashlib.sha256(consent_raw).hexdigest()},
               {"path": str(events_path), "sha256": hashlib.sha256(events_raw).hexdigest(),
                "use": "read-only; ex_date/event dates only"}]
    ex_dates = {"sh." + code: ex_dates_in_window(events, "sh" + code) for code in learning.SYMBOLS}
    non_cash = {"sh." + code: non_cash_events_in_window(events, "sh" + code) for code in learning.SYMBOLS}
    studies = {}
    for task, question in enumerate(learning.TASKS):
        studies[question] = {}
        for code in learning.SYMBOLS:
            symbol = "sh." + code
            try:
                bars, coverage = _load(data_root, consent, code, _FIELDS[task], sources)
            except (OSError, ValueError, UnicodeError, csv.Error) as exc:
                raise ValueError(f"cannot compute sensitivity for {symbol}: {exc}") from exc
            result = study_sensitivity(task, bars, ex_dates[symbol])
            result["coverage"] = {key: coverage[key] for key in (
                "rows_in_window", "valid_rows", "invalid_rows", "first_valid_date", "last_valid_date")}
            studies[question][symbol] = result
    return {"kind": "price_formation_sensitivity", "window": list(WINDOW), "symbols": ["sh." + c for c in learning.SYMBOLS],
            "threshold": {"relative": RELATIVE_CHANGE_THRESHOLD, "note": THRESHOLD_NOTE},
            "variants": [v[0] for v in EX_VARIANTS] + list(CALENDAR_VARIANTS),
            "ex_dates": ex_dates, "non_cash_events_in_window": non_cash, "labels": list(LABELS),
            "sources": sources, "studies": studies, "network_calls": 0, "new_market_backtests": 0,
            "persisted_to_research_memory": False, "task_queue_used": False}


def _fmt(value):
    return "n/a" if value is None else f"{value:.6g}"


def render_markdown(report):
    lines = ["# Price-formation descriptive sensitivity (dev window 2019-01-01..2021-12-31)", "",
             *[f"- {label}" for label in report["labels"]], "", "## Pre-declared rule", "",
             report["threshold"]["note"], "", "## Archived events inside the window", ""]
    for symbol in report["symbols"]:
        lines.append(f"- {symbol}: cash ex_dates {report['ex_dates'][symbol] or 'none archived'}; "
                     f"share split/conversion events touching the window: "
                     f"{report['non_cash_events_in_window'][symbol] or 'none'}")
    for question, by_symbol in report["studies"].items():
        for symbol, result in by_symbol.items():
            base = result["baseline"]
            lines += ["", f"## {question} / {symbol}", "",
                      f"Headline `{base['name']}`: baseline {_fmt(base['headline'])} (n={base['n']}). "
                      f"Flagged variants: {', '.join(result['flagged_variants']) or 'none'}.", "",
                      "| variant | n | dropped | value | abs change | rel change | sign flip | flag |",
                      "|---|---|---|---|---|---|---|---|"]
            for name, variant in result["variants"].items():
                c = variant["change"]
                lines.append(f"| {name} | {variant['n']} | {variant['dropped']} | {_fmt(variant['headline'])} | "
                             f"{_fmt(c['absolute_change'])} | {_fmt(c['relative_change'])} | "
                             f"{c['sign_changed']} | {'FLAG' if c['flag'] else '-'} |")
    lines += ["", "## Scope", "",
              "Descriptive sensitivity only: NOT causal, NOT a trading edge, NOT a backtest. Calendar rules are "
              "proxies without a certified exchange calendar. Source files are the two frozen BaoStock raw "
              "files verified by SHA-256; nothing was written to Research Memory or the task queue."]
    return "\n".join(lines) + "\n"


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--repo", default=".")
    cli.add_argument("--data-root", required=True)
    cli.add_argument("--events", default=None)
    cli.add_argument("--markdown", required=True)
    cli.add_argument("--json", default=None)
    args = cli.parse_args(argv)
    report = build_sensitivity(args.repo, args.data_root, args.events)
    for target in (args.markdown, args.json):
        if target is not None and Path(target).exists():
            raise FileExistsError(f"refusing to overwrite {target}")
    Path(args.markdown).write_text(render_markdown(report), encoding="utf-8")
    if args.json is not None:
        Path(args.json).write_text(json.dumps(report, ensure_ascii=False, indent=1, allow_nan=False), encoding="utf-8")
    print(json.dumps({"markdown": args.markdown, "json": args.json,
                      "flagged": {q: {s: r["flagged_variants"] for s, r in v.items()}
                                  for q, v in report["studies"].items()}}, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
