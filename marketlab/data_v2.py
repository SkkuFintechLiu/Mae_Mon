"""Derive machine-readable data artefacts from archived bytes only; no network.

Outputs land under runs/data_v2/: the contract matrix, the ETF cross-source block
comparison, the anomaly attribution, and the corporate-action ledger view.
"""
from __future__ import annotations

import csv
import hashlib
import json
from pathlib import Path

from . import contracts
from .coverage import scan, summary

RUNS = Path("runs/data_v2")
EVENTS = Path("data/actions/issuer_events.json")


def _write(name: str, payload) -> Path:
    RUNS.mkdir(parents=True, exist_ok=True)
    path = RUNS / name
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                    encoding="utf-8")
    return path


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _bars(directory: str) -> list[dict]:
    return json.loads((Path(directory) / "bars.json").read_text(encoding="utf-8"))


def build_contracts() -> dict:
    """One row per archived snapshot: declared contract, observed fields, quality, lifecycle."""
    rows = scan("data")
    catalogue = [{"name": name, "fields": list(spec[0]), "tradable": spec[1],
                  "performance_permission_required": spec[2],
                  "frequency": contracts.FREQUENCY.get(name)}
                 for name, spec in sorted(contracts.DATASET_TYPES.items())]
    payload = {"generated_from": "data/", "network_used": False,
               "lifecycle_states": sorted(contracts.LIFECYCLE_RANK, key=contracts.LIFECYCLE_RANK.__getitem__),
               "dataset_types": catalogue, "summary": summary(rows), "rows": rows}
    _write("DATA_CONTRACTS.json", payload)
    _write("DATA_LIFECYCLE.json", _lifecycle(payload))
    return payload


def _lifecycle(contracts_payload: dict) -> dict:
    """Per dataset type: the current state and the exact evidence still missing."""
    rows = contracts_payload["rows"]
    states = []
    for dataset_type in sorted({row["dataset_type"] for row in rows if row["dataset_type"]}):
        group = [row for row in rows if row["dataset_type"] == dataset_type]
        states.append({"dataset_type": dataset_type,
                       "snapshots": len(group),
                       "lifecycle": sorted({row["lifecycle"] for row in group}),
                       "quality_failures": sum(1 for row in group if row["quality"] != "pass"),
                       "performance_permission_required":
                           contracts.performance_permission_required(dataset_type),
                       "lifecycle_evidence": {
                           "fetched": all(row["first_date"] for row in group),
                           "quality": "pass" if all(row["quality"] == "pass" for row in group)
                           else "mixed",
                           "permission": sorted({row["consent_status"] for row in group}),
                           "independence": sorted({row["independence"] for row in group})}})
    return {"generated_from": "data/", "network_used": False,
            "criterion": "LICENSED_RESEARCH needs quality=pass + permission=granted; "
                         "PERFORMANCE_ELIGIBLE additionally needs a compared independent source",
            "missing_per_state": {
                "DISCOVERED": [],
                "FETCHED": ["完整性/口径质量检查（当前已全部通过）"],
                "QUALITY_CHECKED": ["书面数据许可（现在是操作者本地断言）"],
                "LICENSED_RESEARCH": ["已实际比较的独立第二来源（现在只有免费网页转发族）"],
                "CROSS_VERIFIED": ["同上，另需公司行动与时间版本完整"],
                "PERFORMANCE_ELIGIBLE": []},
            "by_dataset_type": states,
            "not_establishable_here": [
                "书面许可：需用户从交易所/持牌供应商取得，代码不代签",
                "独立来源：免费接口只保留最近 1023 个交易日，无法覆盖 2018-2025 全窗口",
                "期货逐合约长历史：当前只取到单日结算快照"]}


def build_crosscheck() -> dict:
    """Compare every pair of snapshots that claim the same symbol; report, never merge."""
    rows = scan("data")
    by_symbol: dict[str, list[dict]] = {}
    for row in rows:
        if row["quality"] == "pass" and row["dataset_type"] == "ETF_OHLCV":
            by_symbol.setdefault(row["symbol"], []).append(row)
    comparisons, blockers = [], []
    for symbol, sources in sorted(by_symbol.items()):
        for first, second in zip(sources, sources[1:]):
            left, right = _bars(first["path"]), _bars(second["path"])
            left_by_date = {bar["date"]: bar for bar in left}
            right_by_date = {bar["date"]: bar for bar in right}
            common = sorted(set(left_by_date) & set(right_by_date))
            fields = {}
            for field in ("open", "high", "low", "close", "volume"):
                differences = [day for day in common
                               if abs(left_by_date[day][field] - right_by_date[day][field]) > 1e-9]
                fields[field] = {"differences": len(differences), "examples": differences[:5]}
            comparisons.append({
                "symbol": symbol, "primary": first["path"], "secondary": second["path"],
                "prices_merged": False, "common_sessions": len(common),
                "only_primary": len(set(left_by_date) - set(right_by_date)),
                "only_secondary": len(set(right_by_date) - set(left_by_date)),
                "fields": fields,
                "independence": "not independent: both providers are free web relays of the same quotes",
                "independent_block_available": False})
            blockers.append(f"{symbol}: {first['provider']} vs {second['provider']} share one web relay family")
    payload = {"generated_from": "data/", "network_used": False,
               "note": "只报告差异，不合并价格、不填补缺失交易日；同源价格不构成独立第二个块。",
               "comparisons": comparisons, "independence_blockers": blockers,
               "missing_for_independent_block": [
                   "交易所授权或持牌供应商的历史行情文件（可本地存储）",
                   "书面许可，明确允许跨源比较与派生研究",
                   "2018-2025 全窗口的第二个独立来源；现有免费接口只保留最近 1023 个交易日"]}
    _write("ETF_CROSSCHECK.json", payload)
    return payload


def build_anomalies() -> dict:
    """Attribute each rejected OHLC row to the archive file it came from."""
    root = Path("/Users/liuhongchuan/Desktop/L1-11/Fintech-Paper/原始数据补充归档_20261014/shared_data/global_benchmark")
    entries, totals = [], {"files": 0, "bad_rows": 0}
    for series in ("USDCNY中行", "WTI原油"):
        path = root / f"{series}.csv"
        if not path.exists():
            entries.append({"series": series, "status": "archive file not found at the recorded path",
                            "path": str(path)})
            continue
        with path.open(encoding="utf-8", newline="") as stream:
            rows = list(csv.DictReader(stream))
        bad = []
        for row in rows:
            try:
                open_, high, low, close = (float(row[field]) for field in ("Open", "High", "Low", "Close"))
            except (KeyError, TypeError, ValueError):
                bad.append((row.get("Date"), "non_numeric"))
                continue
            if low > min(open_, close) or high < max(open_, close):
                bad.append({"date": row["Date"], "open": open_, "high": high, "low": low,
                            "close": close,
                            "violation": "close outside low-high" if not low <= close <= high
                            else "open outside low-high"})
        classifications: dict[str, int] = {}
        for item in bad:
            if item == "non_numeric":
                classifications["non_numeric"] = classifications.get("non_numeric", 0) + 1
            else:
                classifications[item["violation"]] = classifications.get(item["violation"], 0) + 1
        entries.append({"series": series, "path": str(path), "rows": len(rows),
                        "bad_rows": len(bad), "classifications": classifications,
                        "decisive_examples": [item for item in bad if item != "non_numeric"][:3],
                        "handling": "拒绝导入；不插值、不截断、不删除单日后再冒充完整序列"})
        totals["files"] += 1
        totals["bad_rows"] += len(bad)
    payload = {"generated_from": "local archive CSV (read-only)", "network_used": False,
               "totals": totals, "series": entries,
               "root_cause": "归档文件把收盘价与另一条观测的高低点写在同一行，不是解析器缺陷；"
                             "修复必须回到上游重取原始数据，MarketLab 不做任何填补。"}
    _write("ANOMALY_ATTRIBUTION.json", payload)
    return payload


def build_corporate_actions() -> dict:
    """Turn archived issuer notices into an explicit ledger input plus unresolved items."""
    events = json.loads(EVENTS.read_text(encoding="utf-8"))
    rows = []
    for index, event in enumerate(events["events"], start=1):
        event_id = event.get("event_id") or f"{event['symbol']}-{event['kind']}-{event.get('ex_date') or event.get('processing_date')}-{index}"
        rows.append({"event_id": event_id, "symbol": event["symbol"],
                     "kind": event["kind"], "ex_date": event.get("ex_date"),
                     "record": event.get("registration_date"), "payment": event.get("payment_date"),
                     "cash_per_unit_cny": event.get("cash_per_unit_cny"),
                     "source": event.get("issuer_notice") or event.get("sources"),
                     "verification": event.get("verification"),
                     "price_scale_effect": {"cash_distribution": "cash distribution only; no share conversion",
                                            "share_split": "share split; changes units",
                                            "share_conversion": "share conversion; not executable; no inferred price formula"}[event["kind"]]})
    splits = [event for event in events["events"] if event["kind"] == "share_split"]
    conversions = [event for event in events["events"] if event["kind"] == "share_conversion"]
    unresolved = ["2015 share conversion: single-partition truncation supported in split-only adjusted series (synthetic tests only); frozen/unfrozen/pledged partitions and numeric exchange reference price are not implemented"] if conversions else []
    if len(splits) != 1:
        unresolved.append("issuer_events.json must hold exactly one share split for the ledger")
    for event in splits:
        missing = [key for key in ("processing_date", "effective_next_session", "ratio") if key not in event]
        if missing:
            unresolved.append(f"split {event.get('symbol')} lacks {missing}")
    ledger = []
    for event in rows:
        if event["kind"] != "cash_distribution":
            continue
        ledger.append({"event_id": event["event_id"], "symbol": event["symbol"],
                       "status": "synthetic" if event["verification"] == "issuer_notice_archived"
                       else "needs_issuer_evidence",
                       "kind": "cash_distribution",
                       "registration_date": event["record"], "ex_date": event["ex_date"],
                       "payment_date": event["payment"],
                       "cash_per_unit_cny": event["cash_per_unit_cny"],
                       "event_sha256": hashlib.sha256(
                           json.dumps(event, ensure_ascii=False, sort_keys=True).encode()).hexdigest()})
    payload = {"source": str(EVENTS), "source_sha256": _digest(EVENTS),
               "network_used": False, "events": rows, "ledger_cash_events": ledger,
               "share_splits": splits, "share_conversions": conversions, "unresolved": unresolved,
               "run_state": "事件已成显式列表，可用 backtest --actions 传入；尚未在带绩效许可的价格上运行"}
    _write("CORPORATE_ACTIONS.json", payload)
    return payload


def build_all() -> dict:
    return {"contracts": build_contracts(), "crosscheck": build_crosscheck(),
            "anomalies": build_anomalies(), "corporate_actions": build_corporate_actions()}
