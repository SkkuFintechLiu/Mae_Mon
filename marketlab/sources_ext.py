"""Direct read-only collectors for public JSON endpoints: Sina, World Bank, exchange days.

Each collector records the request URL, retrieval time and raw bytes, and refuses to
run unless the operator's consent names that exact upstream provider. Parsing lives in
dedicated modules so field meaning can be re-proven offline from the recorded bytes.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
import hashlib
import json
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .data_authorization import DEFAULT_CONSENT_PATH, check_data_access, consent_record, read_consent

SINA_PROVIDER = "Sina Finance kline web endpoint"
SINA_ENDPOINT = "https://quotes.sina.cn/cn/api/json_v2.php/CN_MarketDataService.getKLineData"
# The endpoint returns null once datalen exceeds this; a shorter window cannot be paged, it is refused.
SINA_MAX_ROWS = 1023


def _write(path: Path, payload: bytes) -> str:
    with path.open("xb") as stream:
        stream.write(payload)
    return hashlib.sha256(payload).hexdigest()


def _fetch(url: str, limit: int = 8_000_000) -> bytes:
    with urlopen(Request(url, headers={"User-Agent": "MarketLab/0.3 research"}), timeout=60) as response:
        return response.read(limit)


def fetch_sina(symbol: str, start: str, end: str, output: str | Path, *,
               consent_path: str | Path = DEFAULT_CONSENT_PATH) -> dict:
    """Fetch one Sina daily window (At most SINA_MAX_ROWS sessions; the endpoint cannot page)."""
    if not (len(symbol) == 8 and symbol[:2] in {"sh", "sz"} and symbol[2:].isdigit()):
        raise ValueError("sina adapter requires an sh/sz prefixed security code")
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    if first > last or last >= date.today():
        raise ValueError("require ordered historical dates, ending before today")
    consent_bytes, consent = read_consent(consent_path)
    check_data_access(consent, SINA_PROVIDER, symbol, start, end)
    url = SINA_ENDPOINT + "?" + urlencode({"symbol": symbol, "scale": 240, "ma": "no", "datalen": SINA_MAX_ROWS})
    raw = _fetch(url)
    from .sina_source import parse_payload
    bars = parse_payload(raw)
    window = [bar for bar in bars if start <= bar["date"] <= end]
    if not window:
        raise ValueError("sina returned no rows inside the requested window")
    if window[0]["date"] > start and len(bars) >= SINA_MAX_ROWS:
        raise ValueError("requested window starts before what this endpoint still serves")
    destination = Path(output)
    destination.mkdir(parents=True, exist_ok=True)
    if (destination / "manifest.json").exists():
        raise FileExistsError("snapshot already exists; use a new output directory")
    payload = json.dumps(window, ensure_ascii=False, sort_keys=True, indent=2).encode()
    _write(destination / "sina-daily.json", raw)
    sha = _write(destination / "bars.json", payload)
    _write(destination / "data_access_consent.json", consent_bytes)
    manifest = {
        "symbol": symbol, "provider": SINA_PROVIDER, "adapter": "sina.getKLineData.scale240",
        "retrieved_at": datetime.now(timezone.utc).isoformat(), "adjustment": "none",
        "dataset_type": "ETF_OHLCV", "requested_start": start, "requested_end": end,
        "first_date": window[0]["date"], "last_date": window[-1]["date"], "rows": len(window),
        "bars_sha256": sha, "data_access_consent": consent_record(consent_bytes, consent),
        "sources": [{"url": url, "file": "sina-daily.json", "sha256": hashlib.sha256(raw).hexdigest(),
                     "rows": len(bars), "served_first_date": bars[0]["date"],
                     "served_last_date": bars[-1]["date"], "endpoint_row_cap": SINA_MAX_ROWS,
                     "real_upstream": "quotes.sina.cn"}],
        "units": {"volume": "shares reported by the endpoint (no lot conversion shown)"},
        "limitations": ["免费网页接口，未取得书面许可；不得用于绩效或再分发",
                        "只覆盖接口仍保留的最近 1023 个交易日，不能回补更早区间",
                        "不复权；含分红派息与拆分造成的价格跳空",
                        "字段仅 day/open/high/low/close/volume，无成交额",
                        "未与官方日线或交易所日历核对"],
    }
    with (destination / "manifest.json").open("x", encoding="utf-8") as stream:
        json.dump(manifest, stream, ensure_ascii=False, indent=2)
    return manifest


def fetch_worldbank_facts(indicator: str, country: str, output: str | Path, *,
                          start: str = "1960-01-01", end: str = "2020-01-01",
                          consent_path: str | Path = DEFAULT_CONSENT_PATH) -> dict:
    """Fetch bounded annual observations; reject out-of-window replies, never silently trim."""
    if not (country.isalpha() and country.isupper()) or not indicator.replace(".", "").isalnum():
        raise ValueError("world bank adapter requires an upper-case country code and a plain indicator id")
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    if first.isoformat() != start or last.isoformat() != end or first > last:
        raise ValueError("world bank requires ordered ISO YYYY-MM-DD dates")
    consent_bytes, consent = read_consent(consent_path)
    check_data_access(consent, WORLDBANK_PROVIDER, symbol_for(country, indicator), start, end)
    destination = Path(output)
    if (destination / "manifest.json").exists():
        raise FileExistsError("snapshot already exists; use a new output directory")
    url = (f"https://api.worldbank.org/v2/country/{country}/indicator/{indicator}?"
           + urlencode({"format": "json", "per_page": 20000, "date": f"{first.year:04d}:{last.year:04d}"}))
    raw = _fetch(url)
    from .macro_source import parse_worldbank
    observations = parse_worldbank(raw)
    metadata, records = json.loads(raw.decode("utf-8"))
    if not isinstance(metadata, dict):
        raise ValueError("world bank response metadata is not an object")
    if metadata.get("pages", 1) != 1 or metadata.get("page", 1) != 1:
        raise ValueError("world bank response is paginated; one page is not a complete reply")
    if "total" in metadata and metadata["total"] != len(records):
        raise ValueError("world bank response row count does not match metadata total")
    # Null-valued years are still part of the response scope, not a reason to hide overshoot.
    returned_dates = sorted(f'{record["date"]}-01-01' for record in records)
    if returned_dates[0] < start or returned_dates[-1] > end:
        raise ValueError("world bank response dates exceed the requested window")
    destination.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(observations, ensure_ascii=False, sort_keys=True, indent=2).encode()
    _write(destination / "worldbank-payload.json", raw)
    sha = _write(destination / "bars.json", payload)
    _write(destination / "data_access_consent.json", consent_bytes)
    year_first, year_last = observations[0]["date"], observations[-1]["date"]
    retrieved_at = datetime.now(timezone.utc).isoformat()
    manifest = {
        "symbol": symbol_for(country, indicator), "provider": WORLDBANK_PROVIDER,
        "adapter": "api.worldbank.org.v2.indicator", "dataset_type": "MACRO_OBSERVATION",
        "frequency": "annual", "retrieved_at": retrieved_at, "adjustment": "not_applicable",
        "temporal_metadata": {
            "observation_date_role": "period_start",
            "observation_period_start": year_first,
            "observation_period_end": year_last[:4] + "-12-31",
            "release_timestamp": "unknown", "release_timezone": "unknown",
            "historical_version_date": "unknown", "retrieved_at": retrieved_at,
        },
        "requested_start": start, "requested_end": end,
        "requested_window": {"start": start, "end": end},
        "returned_window": {"start": returned_dates[0], "end": returned_dates[-1]},
        "accepted_window": {"start": year_first, "end": year_last},
        "window_validation": "out_of_bounds_rejected; annual completeness not verified",
        "first_date": year_first, "last_date": year_last, "rows": len(observations),
        "bars_sha256": sha, "data_access_consent": consent_record(consent_bytes, consent),
        "sources": [{"url": url, "file": "worldbank-payload.json",
                     "sha256": hashlib.sha256(raw).hexdigest(), "rows": len(records),
                     "real_upstream": "api.worldbank.org"}],
        "units": {"value": "indicator units as published (no scaling applied)",
                  "date": "observation year as 1 January; the value describes the whole year"},
        "window_semantics": "Jan 1 annual anchors; returned includes null years, accepted excludes nulls",
        "observation_period_note": "Annual period boundaries are derived from observation years, not release times",
        "limitations": ["年度指标，不是可交易价格，也不是日内判断用的高频预期",
                        "世界银行的数值本身是修订后的版本；本快照不含历史版本或发布时点",
                        "无修订版本链，不能用于还原某历史时点已知的信息集"],
    }
    with (destination / "manifest.json").open("x", encoding="utf-8") as stream:
        json.dump(manifest, stream, ensure_ascii=False, indent=2)
    return manifest


WORLDBANK_PROVIDER = "World Bank Indicators API"


def symbol_for(country: str, indicator: str) -> str:
    return f"wb{country}.{indicator}"
