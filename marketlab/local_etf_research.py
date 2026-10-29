"""Offline, scoped CSV bridge for the pre-registered two-ETF research experiment."""
from __future__ import annotations

import argparse
import csv
from datetime import date
import hashlib
import io
import json
import math
from pathlib import Path

from .data_authorization import check_data_access, read_consent

ROOT = Path(__file__).resolve().parents[1]
CONSENT = ROOT / "config/data_access_consent.baostock_etf_research.json"
AUTHORIZATION = ROOT / "config/research_authorization.baostock_etf_research.json"
# Freeze raw inputs before examining any strategy result; fail on changed snapshots.
EXPECTED_SHA256 = {
    "510300": "a64a1cab8c7281fffbb7a2488be6fb8c62c4ee66ea85163f0812e0764974e2b8",
    "510500": "41d27d0e52fbe251ac060491a889a594954750f0dfe81def23a467fcfbd22458",
}
FIELDS = {"symbol", "group", "market", "date", "open", "high", "low", "close", "volume", "tradestatus"}


def load_etfs(data_root: Path, consent: dict, authorization: dict) -> tuple[dict, dict]:
    if (consent.get("provider") != "baostock" or consent.get("network_collection") is not False
            or consent.get("backtest") is not True or consent.get("optimization") is not True
            or consent.get("authorization_id") != authorization.get("authorization_id")
            or authorization.get("symbols") != ["sh.510300", "sh.510500"]
            or authorization.get("live_trading") is not False):
        raise ValueError("independent BaoStock ETF grant is required")
    bars_by_symbol, evidence = {}, {}
    for code, digest in EXPECTED_SHA256.items():
        symbol = "sh." + code
        check_data_access(consent, "baostock", symbol, "2018-01-01", "2025-12-31")
        path = data_root / "daily" / "raw" / (code + ".csv")
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"missing or symlinked raw ETF file: {code}")
        raw = path.read_bytes()
        actual = hashlib.sha256(raw).hexdigest()
        if actual != digest:
            raise ValueError(f"raw ETF SHA256 changed: {code}")
        reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))
        if reader.fieldnames is None or not FIELDS <= set(reader.fieldnames):
            raise ValueError(f"missing ETF columns: {code}")
        bars, previous = [], ""
        for row in reader:
            day = row["date"]
            if (row["symbol"] != code or row["group"] != "etf" or row["market"] != "SH"
                    or date.fromisoformat(day).isoformat() != day or day <= previous):
                raise ValueError(f"invalid ETF symbol or date sequence: {code} {day}")
            previous = day
            if (not "2018-01-01" <= day <= "2025-12-31" or day.startswith("2022-")
                    or (code == "510500" and day >= "2024-01-01")):
                continue
            if row["tradestatus"] not in ("0", "1"):
                raise ValueError(f"invalid ETF trade status: {code} {day}")
            if row["tradestatus"] == "0":
                # Do not present a synthetic filled/unchanged OHLC bar as executable.
                continue
            values = {key: float(row[key]) for key in ("open", "high", "low", "close", "volume")}
            if (not all(math.isfinite(value) for value in values.values())
                    or min(values[key] for key in ("open", "high", "low", "close")) <= 0
                    or values["volume"] <= 0
                    or values["low"] > min(values["open"], values["close"])
                    or values["high"] < max(values["open"], values["close"])):
                raise ValueError(f"invalid tradable ETF OHLCV: {code} {day}")
            bars.append({"date": day, "symbol": symbol, **values})
        if not bars:
            raise ValueError(f"empty ETF research window: {code}")
        evidence[symbol] = {"source": str(path.resolve()), "raw_sha256": actual,
                            "rows_loaded_for_preflight": len(bars), "first": bars[0]["date"], "last": bars[-1]["date"],
                            "test_status": "excluded_due_unresolved_adjustment" if code == "510500" else "eligible"}
        bars_by_symbol[symbol] = bars
    return bars_by_symbol, evidence


def run(data_root: Path, output: Path, *, baseline_only: bool = False) -> dict:
    consent_raw, consent = read_consent(CONSENT)
    authorization_raw = AUTHORIZATION.read_bytes()
    authorization = json.loads(authorization_raw)
    if (authorization.get("optimization") is not True
            or "historical_backtest" not in authorization.get("scope", [])
            or authorization.get("network_collection") is not False):
        raise ValueError("no bounded ETF backtest authorization")
    # All inputs are checked before creating an output directory.
    bars_by_symbol, evidence = load_etfs(data_root, consent, authorization)
    from .fixed_grid import evaluate_baseline, evaluate_fixed_grid
    result = (evaluate_baseline if baseline_only else evaluate_fixed_grid)(
        bars_by_symbol, authorization=authorization, consent=consent)
    record = {"mode": "baseline_only" if baseline_only else "fixed_grid",
              "authorization_sha256": hashlib.sha256(authorization_raw).hexdigest(),
              "consent_sha256": hashlib.sha256(consent_raw).hexdigest(),
              "engine_sha256": hashlib.sha256(Path(__file__).with_name("backtest.py").read_bytes()).hexdigest(),
              "grid_sha256": hashlib.sha256(Path(__file__).with_name("fixed_grid.py").read_bytes()).hexdigest(),
              "adapter_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
              "inputs": evidence, "result": result}
    output.mkdir(parents=True, exist_ok=False)
    for name, content in (("authorization.json", authorization_raw), ("data_access_consent.json", consent_raw),
                          ("result.json", json.dumps(record, ensure_ascii=False, indent=2, allow_nan=False).encode())):
        (output / name).write_bytes(content)
    return record


def main() -> None:
    parser = argparse.ArgumentParser(description="Offline pre-registered two-ETF experiment")
    parser.add_argument("--data-root", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--baseline-only", action="store_true", help="run the unchanged strategy before grid selection")
    args = parser.parse_args()
    result = run(args.data_root, args.output, baseline_only=args.baseline_only)
    print(json.dumps({"output": str(args.output), "inputs": result["inputs"]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
