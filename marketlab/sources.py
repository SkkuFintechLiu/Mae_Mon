"""Read-only AKShare ETF daily collector: code-license-clear, data-license-gated.

AKShare's MIT license covers its code, not the market data it relays. This adapter
therefore runs only when the operator's data-access consent names AKShare's real
upstream provider (checked from a pinned AKShare release before any request), and it
records the version, module path, real upstream URL and raw payload hash so the field
meaning and provenance can be re-verified offline.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
import hashlib
import importlib
import importlib.metadata
import inspect
import sys
import json
import os
from pathlib import Path
import re

from .akshare_source import COLUMNS, SCHEMA_VERSION, parse_payload
from .data import validate_bars
from .data_authorization import (DEFAULT_CONSENT_PATH, check_data_access, consent_record,
                                 read_consent)

# Shortcut: provenance is verified from a local checkout at this pin, not from a download;
# refresh the pin (and re-read the source) whenever the adapter is used against a new release.
PINNED_VERSION = "1.19.1"
PINNED_MODULE = "akshare/fund/fund_etf_em.py"
PINNED_UPSTREAM = "push2his.eastmoney.com"
SYMBOL = re.compile(r"sh51\d{4}")


def _import_module(name: str):
    """Indirection so tests can substitute a fake AKShare without touching sys.modules."""
    return importlib.import_module(name)


def verify_upstream() -> dict:
    """Return the AKShare/upstream provenance this adapter was verified against."""
    try:
        installed = importlib.metadata.version("akshare")
    except importlib.metadata.PackageNotFoundError:
        installed = None
    if installed != PINNED_VERSION:
        raise ValueError(f"AKShare {PINNED_VERSION} is required for verified provenance; "
                         f"installed={installed!r}. Install it and re-read its source first")
    # Never add this package's own directory to sys.path: a local akshare.py must not shadow the pin.
    module = _import_module("akshare.fund.fund_etf_em")
    origin = inspect.getsourcefile(module) or ""
    if not origin.endswith(PINNED_MODULE.replace("/", os.sep)) or \
            Path(origin).resolve().parent == Path(__file__).resolve().parent:
        raise ValueError("akshare module path is not the pinned one")
    if str(Path(__file__).resolve().parent) in sys.path:
        raise ValueError("unsafe sys.path; import akshare from a clean environment")
    source = inspect.getsource(module.fund_etf_hist_em)
    hosts = set(re.findall(r"https?://([A-Za-z0-9.]+)", source))
    if hosts != {PINNED_UPSTREAM}:
        raise ValueError("AKShare upstream host changed; re-read the source before use")
    return {"akshare_version": installed, "upstream_host": PINNED_UPSTREAM,
            "module": Path(origin).name, "function": "fund_etf_hist_em"}


def download(symbol: str, start: str, end: str, output: str | Path, *,
             consent_path: str | Path = DEFAULT_CONSENT_PATH) -> dict:
    if not SYMBOL.fullmatch(symbol):
        raise ValueError("this adapter is restricted to Shanghai 51xxxx ETFs")
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    if first > last or last >= date.today() or first.year < 2000:
        raise ValueError("require ordered historical dates, ending before today")
    # Consent is checked against the verified upstream, never against the wrapper's name.
    provenance = verify_upstream()
    provider = provenance["upstream_host"]
    consent_bytes, consent = read_consent(consent_path)
    check_data_access(consent, provider, symbol, start, end)
    destination = Path(output)
    destination.mkdir(parents=True, exist_ok=True)
    if (destination / "manifest.json").exists():
        raise FileExistsError("snapshot already exists; use a new output directory")
    fund = _import_module("akshare").fund_etf_hist_em
    records, sources = {}, []
    for year in range(first.year, last.year + 1):
        lo = max(first, date(year, 1, 1)).isoformat()
        hi = min(last, date(year, 12, 31)).isoformat()
        retrieved_at = datetime.now(timezone.utc).isoformat()
        frame = fund(symbol=symbol, period="daily", start_date=lo.replace("-", ""),
                     end_date=hi.replace("-", ""), adjust="")
        columns = list(frame.columns)
        body = json.dumps({"schema_version": SCHEMA_VERSION, "symbol": symbol, "year": year,
                           "requested_start": lo, "requested_end": hi, "adjust": "",
                           "retrieved_at": retrieved_at, "columns": columns,
                           "records": [[str(value) for value in row] for row in frame.itertuples(index=False)]},
                          ensure_ascii=False, sort_keys=True, indent=1).encode()
        if columns != COLUMNS:
            raise ValueError("unexpected AKShare column set; field meaning is not verified")
        for bar in parse_payload(body):
            if not lo <= bar["date"] <= hi:
                raise ValueError("AKShare returned a date outside the requested window")
            if bar["date"] in records and records[bar["date"]] != bar:
                raise ValueError("conflicting duplicate daily prices")
            records[bar["date"]] = bar
        name = f"{year}.json"
        with (destination / name).open("xb") as stream:
            stream.write(body)
        sources.append({"year": year, "file": name, "sha256": hashlib.sha256(body).hexdigest(),
                        "rows": len(frame), "requested_start": lo, "requested_end": hi,
                        "retrieved_at": retrieved_at,
                        "remote_call": f"akshare.fund_etf_hist_em(symbol={symbol!r}, period='daily', "
                                       f"start_date={lo.replace('-', '')!r}, end_date={hi.replace('-', '')!r}, adjust='')",
                        "real_upstream": f"https://{provider}"})
    bars = sorted(records.values(), key=lambda bar: bar["date"])
    validate_bars(bars)
    body = json.dumps(bars, ensure_ascii=False, sort_keys=True, indent=2).encode()
    with (destination / "bars.json").open("xb") as stream:
        stream.write(body)
    with (destination / "data_access_consent.json").open("xb") as stream:
        stream.write(consent_bytes)
    manifest = {"symbol": symbol, "provider": provider, "retrieved_at": datetime.now(timezone.utc).isoformat(),
                "adapter": "akshare.fund_etf_hist_em", "adjustment": "none",
                "provenance": provenance, "data_access_consent": consent_record(consent_bytes, consent),
                "requested_start": start, "requested_end": end, "first_date": bars[0]["date"],
                "last_date": bars[-1]["date"], "rows": len(bars),
                "bars_sha256": hashlib.sha256(body).hexdigest(), "sources": sources,
                "limitations": ["AKShare代码为MIT，但行情数据由东方财富转发；未取得书面许可前不得用于绩效",
                                "不复权；不含分红再投资，结果非总收益",
                                "非交易所认证数据，未与第二个独立来源核对",
                                "字段口径按AKShare列名原样记录，语义未逐列核验",
                                "交易日完整性仅按实际返回，未对照官方日历",
                                "成交量单位为源端原值；不用于容量估算"]}
    with (destination / "manifest.json").open("x", encoding="utf-8") as stream:
        json.dump(manifest, stream, ensure_ascii=False, indent=2)
    return manifest
