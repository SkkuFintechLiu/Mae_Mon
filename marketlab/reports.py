"""Reproducible research run: freeze inputs, calculate, preserve results and review."""
from __future__ import annotations

import csv
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

from .backtest import run_backtest, validate_price_basis
from .corporate_actions import split_adjust_bars, validate_cash_actions, validate_share_splits
from .data import load_snapshot, read_snapshot_manifest
from .data_authorization import (DEFAULT_CONSENT_PATH, check_snapshot_access,
                                 consent_record, read_consent)
from .core import TaskStore
from .storage import archive_database_path
from .reconciliation import evaluate_coverage


def _explicit_event_bytes(path: str, label: str) -> bytes:
    """Read a caller-supplied event list; snapshots and oversized files are refused."""
    with Path(path).open("rb") as source:
        content = source.read(1_000_001)
    if len(content) > 1_000_000:
        raise ValueError(f"{label} file exceeds 1 MB")
    try:
        supplied = json.loads(content)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ValueError(f"{label} file must contain valid UTF-8 JSON") from exc
    if not isinstance(supplied, list):
        raise ValueError(f"{label} file must contain an explicit JSON list")
    return content


def run_research(snapshot: str, output: str, config_path: str = "config/backtest_baseline.json",
                 authorization_path: str = "config/research_authorization.json",
                 actions_path: str | None = None, splits_path: str | None = None, *,
                 consent_path: str | Path = DEFAULT_CONSENT_PATH,
                 unpermitted_performance_basis: str | None = None,
                 comparison_path: str | None = None) -> dict:
    # Trusted local operator's scope file, not authenticated remote approval.
    grant_bytes = Path(authorization_path).read_bytes()
    grant = json.loads(grant_bytes)
    if (grant.get("authorization_id") != "user-2026-10-19-backtest"
            or "historical_backtest" not in grant.get("scope", [])
            or grant.get("paper_trading") is not False or grant.get("live_trading") is not False):
        raise ValueError("no applicable local historical-backtest grant")
    consent_bytes, consent = read_consent(consent_path)
    manifest = read_snapshot_manifest(snapshot)
    check_snapshot_access(consent, manifest)
    validate_price_basis([], manifest.get("adjustment", "none"))
    if (manifest["symbol"] not in grant.get("symbols", []) or manifest["first_date"] < grant["data_start"]
            or manifest["last_date"] > grant["data_end"]):
        raise ValueError("snapshot outside local authorized research scope")
    bars, loaded_manifest = load_snapshot(snapshot, consent_path=consent_path)
    if loaded_manifest != manifest:
        raise ValueError("snapshot manifest changed after authorization preflight")
    actions, splits, files = None, None, {}
    if actions_path is not None:
        actions_bytes = _explicit_event_bytes(actions_path, "actions")
        actions = validate_cash_actions(json.loads(actions_bytes), manifest["symbol"], bars)
        files["actions.json"] = actions_bytes
    if splits_path is not None:
        splits_bytes = _explicit_event_bytes(splits_path, "splits")
        splits = validate_share_splits(json.loads(splits_bytes), manifest["symbol"], bars)
        files["splits.json"] = splits_bytes
    supplied = {(split["kind"], split["processing_date"]) for split in splits or []}
    for first, kind, processing, label in (
            ("2015-04-15", "share_conversion", "2015-04-14", "2015 sh510500 share conversion"),
            ("2022-08-29", "share_split", "2022-08-26", "2022 sh510500 share split")):
        if (manifest["symbol"] == "sh510500" and manifest["first_date"] <= first <= manifest["last_date"]
                and (kind, processing) not in supplied):
            raise ValueError(f"unhandled {label}; supply the matching {kind} event or use a window that excludes it")
    price_basis = manifest.get("adjustment", "none")
    if splits:
        # Raw snapshot bars become split-only adjusted copies (never dividend-adjusted); input stays untouched.
        bars = split_adjust_bars(bars, splits, manifest["symbol"])
        price_basis = "split_only"
    granted = sorted({record["provider"] for record in manifest.get("source_records") or
                      [{"provider": manifest["provider"]}]})
    coverage, comparison_bytes = None, None
    if comparison_path is not None:
        comparison_bytes = Path(comparison_path).read_bytes()
        if len(comparison_bytes) > 1_000_000:
            raise ValueError("comparison file exceeds 1 MB")
        coverage = evaluate_coverage(json.loads(comparison_bytes),
                                     {"start": manifest["first_date"], "end": manifest["last_date"]},
                                     manifest["symbol"])
    # A performance claim needs a granted price source, and that grant must be backed by a
    # recorded comparison naming which source is licensed and covered, not by intent alone.
    use_permitted = bool(set(consent.get("permitted_purposes", [])) & {"derived_historical_use",
                                                                      "source_reconciliation"})
    permitted = use_permitted and bool(coverage and coverage["performance_eligible"])
    if unpermitted_performance_basis is not None and (permitted or not unpermitted_performance_basis.strip()):
        raise ValueError("unpermitted_performance_basis only applies to unpermitted prices and must be nonempty")
    labelled = (unpermitted_performance_basis or "").strip() or None
    if not permitted and labelled is None:
        raise ValueError("supplied prices lack a performance-use grant; pass the documented "
                         "unpermitted_performance_basis to label the run as non-authoritative")
    permission = {"performance_use_permitted": permitted,
                  "granted": sorted(consent.get("permitted_purposes", [])),
                  "providers": granted, "basis": labelled,
                  "comparison": coverage}
    if comparison_bytes is not None:
        files["source_comparison.json"] = comparison_bytes
    config_bytes = Path(config_path).read_bytes()
    config = json.loads(config_bytes)
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ") + "-" + manifest["symbol"]
    destination = Path(output) / run_id
    destination.mkdir(parents=True, exist_ok=False)
    (destination / "config.json").write_bytes(config_bytes)
    (destination / "authorization.json").write_bytes(grant_bytes)
    (destination / "data_access_consent.json").write_bytes(consent_bytes)
    (destination / "data_manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2))
    for name, content in files.items():
        (destination / name).write_bytes(content)
    identity = {"run_id": run_id, "authorization_id": "user-2026-10-19-backtest", "snapshot": str(Path(snapshot).resolve()),
                "data_sha256": manifest["bars_sha256"], "config_sha256": hashlib.sha256(config_bytes).hexdigest(),
                "engine_sha256": hashlib.sha256(Path(__file__).with_name("backtest.py").read_bytes()).hexdigest(),
                "strategy_version": "engineering-baseline-v2", "parameter_search": False,
                "return_basis": ("cash_dividend_included_single_price_source" if actions else "price_only"),
                "split_adjustment_applied": True if splits else None,
                **({"price_basis": "split_only"} if splits else {}),
                "action_files": {name: hashlib.sha256(content).hexdigest() for name, content in files.items()},
                "authorization_sha256": hashlib.sha256(grant_bytes).hexdigest(),
                "data_access_consent": consent_record(consent_bytes, consent),
                "status": "running", "not_user_original_strategy": True,
                "performance_use_permitted": permission["performance_use_permitted"],
                "source_coverage": permission["comparison"],
                "unpermitted_performance_basis": permission["basis"]}
    (destination / "run.json").write_text(json.dumps(identity, ensure_ascii=False, indent=2))
    # Register the authorized task before calculation; local receipt is not a model review.
    store = TaskStore(archive_database_path(destination / "tasks.sqlite3"),
                      authorization_id=identity["authorization_id"])
    identity["database"] = str(store.path)
    task = store.submit("A9", "backtest", {"run_id": run_id, "snapshot_sha256": manifest["bars_sha256"]},
                        idempotency_key=run_id, phase="VALIDATION")
    claimed = store.claim(run_id, task_id=task["id"])
    result = run_backtest(bars, config, actions=actions, splits=splits, symbol=manifest["symbol"],
                          permission=permission, price_basis=price_basis)
    identity["return_basis"] = result["metrics"].get("return_basis", "price_only")
    result["run"] = {**identity, "status": "completed"}
    result["data"] = manifest
    result["data"]["limitations"] += (["显式企业行动列表已应用；其完整性和来源由调用者负责", "单行情源结果，非独立行情交叉验证"]
                                       if actions else
                                       ["现金分红未入账；净值/基准都是价格收益而非总收益"])
    result["data"]["limitations"].append("单标的独立账户，不是组合风险分配结果")
    body = json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False)
    receipt = store.complete(task["id"], run_id, "result.json", body, lease_token=claimed["lease_token"])
    (destination / "result.json").write_text(body)
    for key in ("trades", "equity"):
        entries = result.get(key, [])
        if entries and isinstance(entries[0], dict):
            with (destination / f"{key}.csv").open("w", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=list(entries[0]))
                writer.writeheader()
                writer.writerows(entries)
    metrics = json.dumps(result.get("metrics", {}), ensure_ascii=False, indent=2)
    action_note = (f"只纳入 actions.json 显式现金事件（SHA-256 {identity['action_files']['actions.json']}）；事件完整性和来源由调用者负责，未自动导入issuer快照，独立行情核验仍不包含。"
                   if actions else "未纳入现金分红；结果为价格收益而非总收益。")
    permission_note = (f"价格来源许可：{', '.join(permission['providers'])}；性能使用已授权。"
                       if permitted else
                       f"价格来源许可未核实（{', '.join(permission['providers'])}），本结果按{permission['basis']}仅作机制/复现演示，不构成授权或可引用的绩效结论。")
    split_note = (f"已按splits.json（SHA-256 {identity['action_files']['splits.json']}）做仅拆分复权（非分红复权、非总收益）：拆分日前价格除以后续累计比例、成交量相乘，账户整体在复权尺度运行，不做份额换算与进位；拆分日可成交性、官方参考价和零股执行未核验。"
                  if splits else "未处理份额拆分。")
    review = f"""# 回测记录与复盘：{manifest['symbol']}

- 运行：{run_id}
- 历史样本：{manifest['first_date']} — {manifest['last_date']}，{manifest['rows']}行
- 数据：{', '.join(permission['providers'])}，{'仅拆分复权（价格序列，不含分红调整）' if splits else '不复权'}；原始响应及哈希保存在数据快照。
- 性能使用授权：{permission_note}
- 数据权利：本地声明及SHA-256保存在data_access_consent.json / run.json；与研究任务授权独立，本地声明不等于已核验许可证，不允许再分发。
- 方法：20日收盘突破、10日低点退出或20交易日持有上限，信号次日开盘执行。
- 性质：新建工程基线，**不是原始交接策略的回测**；未进行参数优化，不证明有效或可盈利。
- 收益口径：`{identity['return_basis']}`；{action_note}

## 数字结果（程序计算）

```json
{metrics}
```

## 复盘口径与限制

1. 收益、回撤及交易成本应共同判断，不能只看胜率。与同窗口买入持有对比；弱于基准时不能声称具备超额收益。
2. {permission_note}{action_note}{split_note} {'分红未复权的' if splits else '未复权'}价格、单行情源和公司行动完整性仍须在严肃决策前验证。
3. 开盘价格加滑点是估算，不是逐笔成交仿真；不具备历史委托队列、完整停牌/涨跌停状态与容量证据。
4. 手续费及滑点是假设，不是券商报价。未纳入利息、基金其他税费或市场冲击；固定期末平仓是统计约定。
5. 两只现存ETF是预选样本，不能泛化到全部A股；未作交易所第二数据源核验或独立留出验证。
6. 工程检查、认知有效性及交易许可分离。此报告为确定性程序复盘，不冒充A8模型结论或X1外部审查。
7. 下一步先补齐分红及交易状态、原始策略规格，冻结样本外评价计划；不根据本次结果反复调参。

## 原始记录

- 配置：config.json
- 完整结果：result.json
- 逐笔交易：trades.csv（有交易时生成）
- 日净值：equity.csv
- 数据与代码指纹：run.json / data_manifest.json
"""
    (destination / "review.md").write_text(review)
    identity.update(status="completed", receipt=receipt)
    (destination / "run.json").write_text(json.dumps(identity, ensure_ascii=False, indent=2))
    return {"directory": str(destination), "metrics": result.get("metrics", {}), "receipt": receipt}
