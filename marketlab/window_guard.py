"""Refuse to report an incomplete window as a complete history.

A request can succeed and still deliver less than it was asked for. Tencent answers a
two-year window with the tail of it (485-488 bars), answers years before a listing with an
empty list and `code: 0`, and caps one response at 640 bars. Only the last of those is
visible from the row count alone, so the checks here compare *what came back* against
*what should have come back*: the requested window, the listing date, and the trading
calendar.

None of these raise on a provider having no data — an unlisted symbol legitimately has
none. They raise on the window silently covering less than requested.
"""
from __future__ import annotations

from datetime import date, timedelta

# Without an exchange calendar the only bound available is weekdays, which cannot tell a
# holiday from a missing session. Deliberately conservative: it can under-count expected
# bars, never invent them.
WEEKDAYS_ONLY = "weekdays"


class EmptyWindow(ValueError):
    """The provider served no rows where the requested window was expected to have some."""


class TruncatedWindow(ValueError):
    """The rows returned cover less than the requested window."""


class UnresolvedEmptyWindow(ValueError):
    """An empty reply whose reason cannot be established from the evidence available."""


def _weekdays(start: date, end: date) -> int:
    total = 0
    day = start
    while day <= end:
        if day.weekday() < 5:
            total += 1
        day += timedelta(days=1)
    return total


def require_rows(rows: list, *, window: tuple[str, str], provider: str,
                 listing_date: str | None = None) -> list:
    """Return rows, or raise naming why the window came back empty.

    An empty reply is only explained when the requested window ends before the listing
    date. Otherwise suspension, an empty window and a permission failure look identical.
    """
    if rows:
        return rows
    start, end = window
    if listing_date is not None and end < listing_date:
        raise EmptyWindow(f"{provider} served no rows for {start}..{end}: "
                          f"the window ends before the {listing_date} listing")
    raise UnresolvedEmptyWindow(
        f"{provider} served no rows for {start}..{end} and the listing date is unknown; "
        "suspension, an empty window and a permission failure are indistinguishable here")


def require_window_covered(rows: list, *, window: tuple[str, str], provider: str,
                           listing_date: str | None = None) -> list:
    """Raise TruncatedWindow unless the reply reaches both ends it was supposed to.

    This catches incomplete replies that never touch a row cap (485, 488), which a
    cap-only check lets through.
    """
    if not rows:
        return require_rows(rows, window=window, provider=provider, listing_date=listing_date)
    start, end = window
    if listing_date is not None and start < listing_date:
        start = listing_date
    first, last = rows[0]["date"], rows[-1]["date"]
    if last < end:
        raise TruncatedWindow(
            f"{provider} window {start}..{end} stopped at {last}: "
            f"{_weekdays(date.fromisoformat(last) + timedelta(days=1), date.fromisoformat(end))} "
            "weekdays requested after the last returned bar")
    if first > start:
        raise TruncatedWindow(f"{provider} window {start}..{end} began at {first}: "
                              "the reply starts after the requested start")
    return rows


def require_within_cap(count: int, *, cap: int, window: tuple[str, str], provider: str) -> None:
    """Raise when a single reply reaches the provider's row cap (the visible truncation case)."""
    if count >= cap:
        raise TruncatedWindow(f"{provider} returned {count} rows for {window[0]}..{window[1]} "
                              f"at its {cap}-row cap; page the window instead")


def session_difference(rows: list, *, window: tuple[str, str],
                       calendar: list[str] | None = None) -> dict:
    """Compare returned sessions with a calendar, or with weekdays when none is available."""
    start, end = window
    returned = {row["date"] for row in rows}
    if calendar is not None:
        expected = {day for day in calendar if start <= day <= end}
        source = "exchange_calendar"
    else:
        expected, source = set(), WEEKDAYS_ONLY
        day, stop = date.fromisoformat(start), date.fromisoformat(end)
        while day <= stop:
            if day.weekday() < 5:
                expected.add(day.isoformat())
            day += timedelta(days=1)
    missing, extra = sorted(expected - returned), sorted(returned - expected)
    return {"expected_source": source, "expected": len(expected), "returned": len(returned),
            "missing_sessions": missing, "extra_sessions": extra,
            "missing_count": len(missing), "extra_count": len(extra),
            "note": ("与交易所日历比对，缺失即缺失交易日。" if calendar is not None else
                     "无交易所日历，按工作日推断：节假日与缺失交易日无法区分，只报告不判失败。")}


def cross_check_segments(whole: list, segments: list[list], *, window: tuple[str, str],
                         provider: str) -> dict:
    """Compare one whole-window reply against several smaller replies over the same window.

    Agreement means the small requests found nothing the whole request missed. A whole
    reply that silently returns its tail fails: the segments hold sessions it never had.
    """
    whole_dates = [row["date"] for row in whole]
    segment_lists = [[row["date"] for row in part] for part in segments]
    if len(set(whole_dates)) != len(whole_dates):
        raise ValueError(f"{provider} returned a session more than once in one request")
    if any(len(set(part)) != len(part) for part in segment_lists):
        raise ValueError(f"{provider} returned a session more than once within a segment")
    segment_dates = sorted({day for part in segment_lists for day in part})
    only_in_segments = sorted(set(segment_dates) - set(whole_dates))
    only_in_whole = sorted(set(whole_dates) - set(segment_dates))
    return {"window": list(window), "whole_bars": len(whole_dates),
            "segment_bars": len(segment_dates), "only_in_segments": only_in_segments,
            "only_in_whole": only_in_whole,
            "agree": not only_in_segments and not only_in_whole,
            "note": "分段与整段必须逐日一致；整段缺失的交易日说明单次请求被静默截断。"}
