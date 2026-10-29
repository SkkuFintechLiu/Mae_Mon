"""Import an already-collected A-share CSV archive as a read-only snapshot.

The adapter copies bytes it did not fetch: every input is hashed, declared in the
manifest, and re-verified on load, so an edited archive file is refused.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import re
from datetime import date, datetime, timezone
from pathlib import Path

from .data import validate_bars
from .data_authorization import (DEFAULT_CONSENT_PATH, check_data_access, consent_record,
                                 read_consent)

ARCHIVE_PROVIDER = "Local A-share archive (AKShare wrappers over Sina/Tencent)"
COLUMNS = ["Date", "Open", "High", "Low", "Close", "Volume"]
MANIFEST_COLUMNS = ["code", "source", "category", "adjust", "start_date", "end_date", "rows"]


def _manifest_rows(root: Path) -> dict[str, dict]:
    candidates = sorted(root.glob("manifest_ashare*.csv"))
    if len(candidates) != 1:
        raise ValueError("archive must contain exactly one manifest_ashare*.csv")
    with candidates[0].open(newline="", encoding="utf-8-sig") as stream:
        reader = csv.DictReader(stream)
        if reader.fieldnames != MANIFEST_COLUMNS:
            raise ValueError("archive manifest columns do not match the pinned schema")
        rows = list(reader)
    codes = [row["code"] for row in rows]
    if len(set(codes)) != len(codes):
        raise ValueError("archive manifest lists a code more than once")
    return {row["code"]: row for row in rows}


def _parse_csv(body: bytes, label: str) -> list[dict]:
    try:
        rows = list(csv.reader(io.StringIO(body.decode("utf-8-sig"))))
    except (UnicodeDecodeError, csv.Error) as exc:
        raise ValueError(f"archive CSV is not valid UTF-8 CSV: {label}") from exc
    if not rows or rows[0] != COLUMNS:
        raise ValueError(f"archive CSV columns do not match the pinned schema: {label}")
    bars, previous = [], ""
    for index, row in enumerate(rows[1:], start=2):
        if len(row) != len(COLUMNS):
            raise ValueError(f"archive CSV row {index} has the wrong number of fields: {label}")
        try:
            day = date.fromisoformat(row[0]).isoformat()
            numbers = [float(value) for value in row[1:]]
        except ValueError as exc:
            raise ValueError(f"archive CSV row {index} is not ISO date plus numbers: {label}") from exc
        if day <= previous or not all(math.isfinite(value) for value in numbers):
            raise ValueError(f"archive CSV dates must increase and values be finite: {label}")
        opening, high, low, close, volume = numbers
        bars.append({"date": day, "open": opening, "high": high, "low": low, "close": close, "volume": volume})
        previous = day
    return bars


BENCHMARK_DIR = "global_benchmark"


def _benchmark_path(root: Path, name: str) -> Path:
    if not re.fullmatch(r"[^/\\]{1,40}", name):
        raise ValueError("benchmark name must be a single plain filename component")
    return root / BENCHMARK_DIR / f"{name}.csv"


def import_benchmark(name: str, archive: str | Path, output: str | Path, *,
                     consent_path: str | Path = DEFAULT_CONSENT_PATH) -> dict:
    """Copy one archived index/rate/futures benchmark CSV into a snapshot after consent."""
    root = Path(archive)
    source = _benchmark_path(root, name)
    signed = root / "market_data_audit" / "manifest_global_benchmark_2005_2025.csv"
    try:
        body, declared_rows = source.read_bytes(), None
        with signed.open(newline="", encoding="utf-8") as stream:
            for row in csv.DictReader(stream):
                if row.get("name") == name:
                    declared_rows = int(row["rows"])
    except (OSError, KeyError, ValueError) as exc:
        raise ValueError(f"archived benchmark is missing or undeclared: {name}") from exc
    if declared_rows is None:
        raise ValueError(f"archived benchmark is missing or undeclared: {name}")
    consent_bytes, consent = read_consent(consent_path)
    bars = _parse_csv(body, f"{name}.csv")
    validate_bars(bars)
    if len(bars) != declared_rows:
        raise ValueError(f"archived benchmark disagrees with the archive manifest: {name}")
    symbol = f"idx{name}"
    check_data_access(consent, ARCHIVE_PROVIDER, symbol, bars[0]["date"], bars[-1]["date"])
    destination = Path(output)
    destination.mkdir(parents=True, exist_ok=True)
    if (destination / "manifest.json").exists():
        raise FileExistsError("snapshot already exists; use a new output directory")
    payload = json.dumps(bars, ensure_ascii=False, sort_keys=True, indent=2).encode()
    for name_, blob in (("bars.json", payload), ("data_access_consent.json", consent_bytes),
                        (f"archive-{name}.csv", body)):
        with (destination / name_).open("xb") as stream:
            stream.write(blob)
    manifest = {
        "symbol": symbol, "provider": ARCHIVE_PROVIDER, "retrieved_at": datetime.now(timezone.utc).isoformat(),
        "data_access_consent": consent_record(consent_bytes, consent),
        "requested_start": bars[0]["date"], "requested_end": bars[-1]["date"],
        "first_date": bars[0]["date"], "last_date": bars[-1]["date"], "rows": len(bars),
        "adjustment": "not_applicable", "bars_sha256": hashlib.sha256(payload).hexdigest(),
        "sources": [{"url": str(source), "file": f"archive-{name}.csv",
                     "sha256": hashlib.sha256(body).hexdigest(), "rows": len(bars),
                     "archive_declared_rows": declared_rows}],
        "limitations": ["导入的是第三方归档；上游供应商与再分发权利未核实",
                        "指数/国债/汇率序列不是可交易标的，不得当作可成交价格",
                        "国债收益率与汇率序列的 Volume 列为 0，不具容量含义；OHLC 常等于收盘",
                        "仅供本地研究；本地可读不代表有权分发"],
    }
    with (destination / "manifest.json").open("x", encoding="utf-8") as stream:
        json.dump(manifest, stream, ensure_ascii=False, indent=2)
    return manifest


def import_archive(code: str, archive: str | Path, output: str | Path, *,
                   consent_path: str | Path = DEFAULT_CONSENT_PATH) -> dict:
    """Copy one stock's archived CSV into a MarketLab snapshot after consent and schema checks."""
    if not re.fullmatch(r"\d{6}", code):
        raise ValueError("archive import requires a six-digit stock code")
    root = Path(archive)
    declared = _manifest_rows(root).get(code)
    if declared is None:
        raise ValueError(f"archive manifest does not declare code {code}")
    source = root / "ashare_full_data" / f"{code}.csv"
    try:
        body = source.read_bytes()
    except OSError as exc:
        raise ValueError(f"archived CSV is missing for code {code}") from exc
    consent_bytes, consent = read_consent(consent_path)
    bars = _parse_csv(body, f"{code}.csv")
    validate_bars(bars)
    if (declared["adjust"] != "qfq" or not declared["source"].startswith("akshare.")
            or len(bars) != int(declared["rows"])
            or bars[0]["date"] != declared["start_date"] or bars[-1]["date"] != declared["end_date"]):
        raise ValueError(f"archived CSV disagrees with the archive manifest for code {code}")
    symbol = f"ash{code}"
    check_data_access(consent, ARCHIVE_PROVIDER, symbol, bars[0]["date"], bars[-1]["date"])
    destination = Path(output)
    destination.mkdir(parents=True, exist_ok=True)
    if (destination / "manifest.json").exists():
        raise FileExistsError("snapshot already exists; use a new output directory")
    for name, payload in (("bars.json", json.dumps(bars, ensure_ascii=False, sort_keys=True, indent=2).encode()),
                          ("data_access_consent.json", consent_bytes),
                          (f"archive-{code}.csv", body)):
        with (destination / name).open("xb") as stream:
            stream.write(payload)
    manifest = {
        "symbol": symbol, "provider": ARCHIVE_PROVIDER, "retrieved_at": datetime.now(timezone.utc).isoformat(),
        "data_access_consent": consent_record(consent_bytes, consent),
        "requested_start": bars[0]["date"], "requested_end": bars[-1]["date"],
        "first_date": bars[0]["date"], "last_date": bars[-1]["date"], "rows": len(bars),
        "adjustment": "qfq", "bars_sha256": hashlib.sha256((destination / "bars.json").read_bytes()).hexdigest(),
        "sources": [{"url": str(source), "file": f"archive-{code}.csv",
                     "sha256": hashlib.sha256(body).hexdigest(), "rows": len(bars),
                     "archive_declared_source": declared["source"], "archive_adjust": declared["adjust"]}],
        "limitations": ["导入的是第三方归档，MarketLab 未抓取也未核实其上游权限",
                        "前复权价会随后续除权改写历史；本快照只固定导入时点，无法复原采集时点",
                        "个股无分红账本；现金分红/拆并股未建模", "不与不复权 ETF 基线混用",
                        "仅供本地研究；本地可读不代表有权分发"],
    }
    with (destination / "manifest.json").open("x", encoding="utf-8") as stream:
        json.dump(manifest, stream, ensure_ascii=False, indent=2)
    return manifest
