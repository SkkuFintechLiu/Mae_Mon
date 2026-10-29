"""Summarise contract-level coverage across an archived futures history.

One archive document per trading day is not a usable series. This walks the archived days,
re-verifies every file against its manifest, and reports which contracts have how many
sessions, so the answer to "do we have per-contract history?" is a measured number.
"""
from __future__ import annotations

import json
from pathlib import Path

from .coverage import _verify


def coverage(root: str | Path, *, min_sessions: int = 1) -> dict:
    """Per-contract session counts from verified daily archives; nothing is stitched or filled."""
    base = Path(root)
    directories = sorted(path for path in base.iterdir() if path.is_dir()) if base.is_dir() else []
    days, failed = [], []
    sessions: dict[str, dict] = {}
    products: dict[str, set] = {}
    for directory in directories:
        manifest = None
        try:
            declared = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            declared = {}
        dataset_type = declared.get("dataset_type", "FUTURES_SETTLEMENT_DAY")
        manifest, failure, bars = _verify(directory, dataset_type)
        if failure:
            failed.append({"path": str(directory), "failure": failure})
            continue
        served = manifest["first_date"]
        days.append({"date": served, "venue": manifest.get("venue"), "rows": manifest["rows"],
                     "traded_rows": manifest.get("traded_rows"),
                     "bars_sha256": manifest["bars_sha256"]})
        for row in bars:
            contract = row.get("contract")
            if not contract:
                continue
            entry = sessions.setdefault(contract, {"product": row.get("product"), "sessions": 0,
                                                   "first": served, "last": served,
                                                   "traded_sessions": 0})
            entry["sessions"] += 1
            entry["first"] = min(entry["first"], served)
            entry["last"] = max(entry["last"], served)
            entry["traded_sessions"] += 1 if row.get("traded") else 0
            products.setdefault(str(row.get("product")), set()).add(contract)
    if not days:
        raise ValueError("no verified futures day archives under the given root")
    dated = sorted(days, key=lambda item: item["date"])
    qualify = {name: info for name, info in sessions.items() if info["sessions"] >= min_sessions}
    return {
        "root": str(base), "day_archives": len(dated), "verification_failed": failed,
        "window": [dated[0]["date"], dated[-1]["date"]],
        "total_contract_sessions": sum(info["sessions"] for info in sessions.values()),
        "contracts": len(sessions), "contracts_at_min_sessions": len(qualify),
        "min_sessions": min_sessions,
        "products": {product: {"contracts": len(names)} for product, names in sorted(products.items())},
        "longest_lived": sorted(
            ({"contract": name, **info} for name, info in sessions.items()),
            key=lambda item: item["sessions"], reverse=True)[:20],
        "note": "逐合约计数基于已校验归档；不拼接连续合约、不填补缺失交易日、不推断换月规则。",
    }
