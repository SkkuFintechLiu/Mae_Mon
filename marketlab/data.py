"""Raw daily ETF snapshots from Tencent; no repository scripts are executed."""
from __future__ import annotations

import hashlib
import json
import math
import re
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .data_authorization import (DEFAULT_CONSENT_PATH, TENCENT_PROVIDER, check_data_access,
                                 check_snapshot_access, consent_record, read_consent)

ENDPOINT = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"


def validate_bars(bars: list[dict]) -> None:
    if not bars:
        raise ValueError("empty price history")
    previous = ""
    for bar in bars:
        current = date.fromisoformat(bar["date"]).isoformat()
        prices = [float(bar[k]) for k in ("open", "high", "low", "close")]
        volume = float(bar["volume"])
        if current <= previous or not all(math.isfinite(v) and v > 0 for v in prices):
            raise ValueError("dates must increase and prices must be finite and positive")
        if not math.isfinite(volume) or volume < 0:
            raise ValueError("invalid volume")
        if bar["low"] > min(bar["open"], bar["close"]) or bar["high"] < max(bar["open"], bar["close"]):
            raise ValueError("invalid OHLC range")
        previous = current


def download(symbol: str, start: str, end: str, output: str | Path, *,
             consent_path: str | Path = DEFAULT_CONSENT_PATH) -> dict:
    if not re.fullmatch(r"sh51\d{4}", symbol):
        raise ValueError("this adapter is restricted to Shanghai 51xxxx ETFs")
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    if first > last or last >= date.today() or first.year < 2000:
        raise ValueError("require ordered historical dates, ending before today")
    consent_bytes, consent = read_consent(consent_path)
    check_data_access(consent, TENCENT_PROVIDER, symbol, start, end)
    destination = Path(output)
    destination.mkdir(parents=True, exist_ok=True)
    if (destination / "manifest.json").exists():
        raise FileExistsError("snapshot already exists; use a new output directory")
    rows, sources = {}, []
    for year in range(first.year, last.year + 1):
        lo = max(first, date(year, 1, 1)).isoformat()
        hi = min(last, date(year, 12, 31)).isoformat()
        url = ENDPOINT + "?" + urlencode({"param": f"{symbol},day,{lo},{hi},640,"})
        request = Request(url, headers={"User-Agent": "MarketLab/0.2 research"})
        with urlopen(request, timeout=30) as response:
            raw = response.read(8_000_000)
        payload = json.loads(raw)
        if payload.get("code") != 0:
            raise ValueError(f"provider rejected request for {year}")
        entries = payload.get("data", {}).get(symbol, {}).get("day", [])
        if not entries or len(entries) >= 640:
            raise ValueError(f"missing or truncated raw annual history: {year}")
        for entry in entries:
            day, opening, close, high, low, volume = entry[:6]
            if not lo <= day <= hi:
                raise ValueError("provider returned date outside requested window")
            bar = dict(date=day, open=float(opening), close=float(close), high=float(high), low=float(low), volume=float(volume))
            if day in rows and rows[day] != bar:
                raise ValueError("conflicting duplicate daily prices")
            rows[day] = bar
        raw_name = f"{year}.json"
        with (destination / raw_name).open("xb") as stream:
            stream.write(raw)
        sources.append({"url": url, "file": raw_name, "sha256": hashlib.sha256(raw).hexdigest(), "rows": len(entries)})
    bars = sorted(rows.values(), key=lambda bar: bar["date"])
    validate_bars(bars)
    body = json.dumps(bars, ensure_ascii=False, sort_keys=True, indent=2).encode()
    with (destination / "bars.json").open("xb") as stream:
        stream.write(body)
    with (destination / "data_access_consent.json").open("xb") as stream:
        stream.write(consent_bytes)
    manifest = {"symbol": symbol, "provider": TENCENT_PROVIDER, "retrieved_at": datetime.now(timezone.utc).isoformat(),
                "data_access_consent": consent_record(consent_bytes, consent),
                "requested_start": start, "requested_end": end, "first_date": bars[0]["date"], "last_date": bars[-1]["date"],
                "rows": len(bars), "adjustment": "none", "bars_sha256": hashlib.sha256(body).hexdigest(), "sources": sources,
                "limitations": ["非交易所认证数据，未与第二来源核对", "不复权；不含分红再投资，结果非总收益", "仅供本地研究；免费可读不代表授权批量分发", "交易日完整性仅按实际返回，未对照官方日历", "成交量单位为源端原值；不用于容量估算"]}
    with (destination / "manifest.json").open("x", encoding="utf-8") as stream:
        json.dump(manifest, stream, ensure_ascii=False, indent=2)
    return manifest


def read_snapshot_manifest(directory: str | Path) -> dict:
    manifest = json.loads((Path(directory) / "manifest.json").read_text(encoding="utf-8"))
    if not isinstance(manifest, dict):
        raise ValueError("snapshot manifest must be an object")
    return manifest


def load_snapshot(directory: str | Path, *,
                  consent_path: str | Path = DEFAULT_CONSENT_PATH) -> tuple[list[dict], dict]:
    _, consent = read_consent(consent_path)
    root = Path(directory)
    manifest = read_snapshot_manifest(root)
    check_snapshot_access(consent, manifest)
    archived_consent = manifest.get("data_access_consent")
    if archived_consent is not None:
        if not isinstance(archived_consent, dict) or archived_consent.get("file") != "data_access_consent.json":
            raise ValueError("invalid snapshot consent record")
        archived = (root / "data_access_consent.json").read_bytes()
        if (hashlib.sha256(archived).hexdigest() != archived_consent.get("sha256")
                or json.loads(archived) != archived_consent.get("document")):
            raise ValueError("snapshot data access consent hash/document mismatch")
    raw = (root / "bars.json").read_bytes()
    if hashlib.sha256(raw).hexdigest() != manifest["bars_sha256"]:
        raise ValueError("price snapshot hash mismatch")
    for source in manifest["sources"]:
        name = source["file"]
        if Path(name).name != name:
            raise ValueError("invalid snapshot source filename")
        if hashlib.sha256((root / name).read_bytes()).hexdigest() != source["sha256"]:
            raise ValueError("raw source hash mismatch")
    bars = json.loads(raw)
    validate_bars(bars)
    if bars[0]["date"] != manifest["first_date"] or bars[-1]["date"] != manifest["last_date"]:
        raise ValueError("snapshot date metadata does not match bars")
    return bars, manifest
