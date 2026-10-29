"""Probe what a source can serve for one symbol: first bar, pagination cap, last bar.

A request can succeed and still be useless: Tencent answers HTTP 200 with `code: 0` and an
empty `day` list for every year before a symbol's history starts, and caps one response at
640 bars. Both facts are invisible to a request-status check, so this asks the provider
where its history actually begins instead of trusting an "ok" reply.

Only reads what the provider already serves; it never writes a snapshot and never treats
a probe as permission to use the data.
"""
from __future__ import annotations

import json
from urllib.parse import urlencode
from urllib.request import Request, urlopen

ENDPOINT = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
PAGE_CAP = 640


def _day_count(symbol: str, start: str, end: str) -> int:
    """Bars Tencent returns for one window; an error reply is a failure, not an empty window."""
    url = ENDPOINT + "?" + urlencode({"param": f"{symbol},day,{start},{end},{PAGE_CAP},"})
    with urlopen(Request(url, headers={"User-Agent": "MarketLab/source-probe"}), timeout=30) as response:
        payload = json.loads(response.read(8_000_000).decode("utf-8"))
    if payload.get("code") != 0:
        raise ValueError(f"provider rejected the probe for {symbol}: code={payload.get('code')}")
    return len(((payload.get("data") or {}).get(symbol) or {}).get("day") or [])


def tencent_first_year(symbol: str, *, start_year: int = 2000, end_year: int | None = None) -> int | None:
    """Earliest calendar year with at least one bar, found by bisection; None if none is served."""
    from datetime import date

    last = end_year or date.today().year - 1
    if _day_count(symbol, f"{start_year}-01-01", f"{start_year}-12-31") > 0:
        return start_year
    empty, served = start_year, None
    for year in range(start_year + 1, last + 1):
        if _day_count(symbol, f"{year}-01-01", f"{year}-12-31") > 0:
            served = year
            break
        empty = year
    if served is None:
        return None
    # Narrow the cross-year window until only the first served year is left in it.
    low, high = empty, served
    while high - low > 1:
        middle = (low + high) // 2
        if _day_count(symbol, f"{middle}-01-01", f"{served}-12-31") >= _day_count(symbol, f"{served}-01-01", f"{served}-12-31"):
            low = middle
        else:
            high = middle
    return high


def probe_tencent(symbol: str, first_year: int, *, last_year: int) -> dict:
    """What each year of a requested window can actually deliver, plus the 640-bar cap check."""
    per_year = {}
    for year in range(first_year, last_year + 1):
        per_year[year] = _day_count(symbol, f"{year}-01-01", f"{year}-12-31")
    capped = [year for year, count in per_year.items() if count >= PAGE_CAP]
    two_year = _day_count(symbol, f"{first_year}-01-01", f"{last_year}-12-31")
    return {"symbol": symbol, "endpoint": ENDPOINT, "page_cap": PAGE_CAP,
            "per_year": {str(year): count for year, count in per_year.items()},
            "years_with_no_bars": [str(year) for year, count in per_year.items() if count == 0],
            "years_at_cap": [str(year) for year in capped],
            "single_request_over_window": two_year,
            "single_request_truncates": two_year >= PAGE_CAP,
            "note": "空列表是历史起点之外，不是网络失败；单次请求最多返回 640 根，跨多年必须分页。"}
