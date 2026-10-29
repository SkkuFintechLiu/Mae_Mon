"""Four fixed local daily-bar observations; no orders, fills, performance or persistence."""
from __future__ import annotations

from collections import Counter
import csv
from datetime import date
import hashlib
import io
import math
from pathlib import Path
from statistics import fmean, median, pstdev

from .data_authorization import check_data_access, read_consent
from .local_etf_research import EXPECTED_SHA256

# Public, bounded A-D order; question must be one of these exact names.
TASKS = ("market_learning_opening_gap", "market_learning_range_volatility",
         "market_learning_volume_price", "market_learning_execution_delay")
CONSENT = "config/data_access_consent.baostock_etf_research.json"
WINDOW = ("2019-01-01", "2021-12-31")
SYMBOLS = ("510300", "510500")
VOLATILITY_LOOKBACK = 20
VOLATILITY_STATE_BOUNDARY = 0.01  # Fixed daily population SD, not fitted or annualized.
OPEN_GAP_BOUNDARY = 0.10  # Diagnostic reference only, not a verified exchange limit.
_FIELDS = (("open", "close"), ("open", "high", "low", "close"),
           ("close", "volume"), ("open", "close"))
_CLAIMS = (
    "开盘相对前一日收盘的跳空是隔夜价格变化代理，不揭示隔夜成交或消息因果。",
    "当日高低区间与严格过去20个收盘变动的波动状态作描述比较，不是预测检验。",
    "日成交量与同日绝对收盘价格变化的相关仅是聚合观察，不代表主动买卖或订单流。",
    "同一观察锚点后t+1和t+2开盘差描述延迟敏感性，不是实际或模拟成交。",
)
_ALTERNATIVES = (
    ["新闻、隔夜外部市场、ETF折溢价或公司行动均可能改变开盘。",
     "供应商价格尺度、缺失会话或错误也能产生表面跳空。"],
    ["共同市场冲击、价格尺度和公司行动会同时影响历史波动与区间。",
     "日线极值忽略盘中路径；分组关系可能只是样本构成差异。"],
    ["共同信息冲击、波动和机构调仓可同时影响量与价格。",
     "成交量口径、公司行动和极端值可造成相关；聚合相关不识别方向。"],
    ["后一天新闻和市场状态改变可造成开盘差，不是延迟的因果成本。",
     "停牌、交易限制、盘口深度和订单队列未观测；开盘价不保证任何数量可成交。"],
)
_IMPACTS = (
    "研究信号与可交易开盘必须分时；不把隔夜跳空当成可在前收盘捕获的收益。",
    "当日high/low只能事后描述，不能回填为当日开盘的执行或风控信息。",
    "当日volume/close只能事后描述，不能伪装成开盘时可见的流动性或资金流指标。",
    "执行假设需另验交易状态、限价、深度、费用、部分成交和订单时序；本记录不提供成交规则。",
)


def _summary(values):
    return {"count": len(values), "mean": fmean(values) if values else None,
            "median": median(values) if values else None,
            "min": min(values) if values else None, "max": max(values) if values else None}


def _correlation(pairs):
    if len(pairs) < 2:
        return None
    xs, ys = zip(*pairs)
    mx, my = fmean(xs), fmean(ys)
    xx = sum((x - mx) ** 2 for x in xs)
    yy = sum((y - my) ** 2 for y in ys)
    if not xx or not yy:
        return None
    return sum((x - mx) * (y - my) for x, y in pairs) / math.sqrt(xx * yy)


def _load(data_root, consent, code, fields, sources):
    # Authorize before opening/hash-reading even a missing or corrupt price file.
    check_data_access(consent, "baostock", "sh." + code, *WINDOW)
    path = data_root / "daily" / "raw" / (code + ".csv")
    if path.resolve() != path or not path.is_file():
        raise ValueError("missing or symlinked raw ETF file")
    raw = path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    source = {"path": str(path), "sha256": digest, "expected_sha256": EXPECTED_SHA256[code],
              "provider": "baostock", "symbol": "sh." + code, "adjustment": "raw",
              "parsed_window": list(WINDOW), "hash_scope": "whole frozen file; no out-of-window numeric parsing"}
    source["integrity"] = "VERIFIED" if digest == EXPECTED_SHA256[code] else "FAILED"
    sources.append(source)
    if source["integrity"] != "VERIFIED":
        raise ValueError("frozen raw ETF SHA256 changed")
    reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))
    required = {"date", "symbol", "group", "market", "tradestatus", *fields}
    missing = sorted(required - set(reader.fieldnames or []))
    coverage = {"requested_window": list(WINDOW), "available_fields": reader.fieldnames or [],
                "required_fields": sorted(required), "missing_fields": missing,
                "rows_in_window": 0, "valid_rows": 0, "invalid_rows": 0,
                "invalid_reasons": {}, "outside_window_rows_not_analyzed": 0,
                "first_valid_date": None, "last_valid_date": None,
                "calendar_completeness": "NOT_VERIFIED; adjacent rows are not certified exchange sessions"}
    selected = []
    for row in reader:
        day = row.get("date") or ""
        if WINDOW[0] <= day <= WINDOW[1]:
            selected.append(row)
        else:
            coverage["outside_window_rows_not_analyzed"] += 1
    coverage["rows_in_window"] = len(selected)
    counts = Counter(row["date"] for row in selected)
    invalid, bars, previous = Counter(), [], ""
    for row in selected:
        day = row["date"]
        reason = None
        try:
            if missing:
                raise ValueError("missing_fields")
            if date.fromisoformat(day).isoformat() != day or day <= previous or counts[day] != 1:
                raise ValueError("invalid_duplicate_or_unordered_date")
            if row["symbol"] != code or row["group"] != "etf" or row["market"] != "SH":
                raise ValueError("invalid_identity")
            if row["tradestatus"] != "1":
                raise ValueError("not_reported_tradable")
            values = {key: float(row[key]) for key in fields}
            if (not all(math.isfinite(v) and v > 0 for v in values.values())
                    or ("low" in values and (values["low"] > min(values["open"], values["close"])
                                             or values["high"] < max(values["open"], values["close"])))):
                raise ValueError("invalid_numeric_or_ohlc")
        except (ValueError, TypeError, KeyError) as exc:
            reason = str(exc) if str(exc) in {"missing_fields", "invalid_duplicate_or_unordered_date",
                "invalid_identity", "not_reported_tradable", "invalid_numeric_or_ohlc"} else "invalid_numeric_or_date"
        previous = max(previous, day)
        if reason:
            invalid[reason] += 1
            bars.append(None)  # Never bridge an invalid/suspended row to invent adjacency.
        else:
            bars.append({"date": day, **values})
    valid = [bar for bar in bars if bar is not None]
    coverage.update(valid_rows=len(valid), invalid_rows=sum(invalid.values()), invalid_reasons=dict(invalid),
                    first_valid_date=valid[0]["date"] if valid else None,
                    last_valid_date=valid[-1]["date"] if valid else None)
    return bars, coverage


def _observe(bars, task):
    facts, observations, skipped = {}, [], 0
    for i, current in enumerate(bars):
        if current is None:
            continue
        if task == 3:
            triple = bars[i:i + 3]
            if len(triple) != 3 or any(bar is None for bar in triple):
                skipped += 1
                continue
            anchor, next_open, delayed = triple
            observations.append({"anchor_date": anchor["date"], "t_plus_1_date": next_open["date"],
                "t_plus_2_date": delayed["date"],
                "open_difference_cny": delayed["open"] - next_open["open"],
                "open_difference_fraction": delayed["open"] / next_open["open"] - 1,
                "next_open_gap_fraction": next_open["open"] / anchor["close"] - 1,
                "delayed_open_gap_fraction": delayed["open"] / next_open["close"] - 1})
            continue
        if i < 1 or bars[i - 1] is None:
            skipped += 1
            continue
        prior = bars[i - 1]
        change = current["close"] / prior["close"] - 1
        if task == 0:
            observations.append({"date": current["date"], "previous_date": prior["date"],
                "opening_gap_fraction": current["open"] / prior["close"] - 1,
                "intraday_open_close_fraction": current["close"] / current["open"] - 1})
        elif task == 1:
            # Return window ends at t-1: 20 returns need 21 strictly past closes.
            past = bars[max(0, i - VOLATILITY_LOOKBACK - 1):i]
            if len(past) != VOLATILITY_LOOKBACK + 1 or any(bar is None for bar in past):
                skipped += 1
                continue
            returns = [b["close"] / a["close"] - 1 for a, b in zip(past, past[1:])]
            volatility = pstdev(returns)
            observations.append({"date": current["date"], "past_window_end": prior["date"],
                "past_daily_volatility": volatility,
                "state": "below_1pct" if volatility < VOLATILITY_STATE_BOUNDARY else "at_or_above_1pct",
                "range_over_previous_close": (current["high"] - current["low"]) / prior["close"]})
        else:
            observations.append({"date": current["date"], "volume_vendor_units": current["volume"],
                "absolute_close_change_cny": abs(current["close"] - prior["close"]),
                "absolute_close_change_fraction": abs(change)})
    if task == 0:
        facts = {"opening_gap_fraction": _summary([r["opening_gap_fraction"] for r in observations]),
                 "intraday_open_close_fraction": _summary([r["intraday_open_close_fraction"] for r in observations])}
    elif task == 1:
        facts = {state: _summary([r["range_over_previous_close"] for r in observations if r["state"] == state])
                 for state in ("below_1pct", "at_or_above_1pct")}
    elif task == 2:
        facts = {"volume_vs_absolute_cny_change_pearson": _correlation([
                     (r["volume_vendor_units"], r["absolute_close_change_cny"]) for r in observations]),
                 "volume_vs_absolute_fraction_change_pearson": _correlation([
                     (r["volume_vendor_units"], r["absolute_close_change_fraction"]) for r in observations]),
                 "undefined_correlation": "null means fewer than two pairs or zero variance; no p-values or causal claim"}
    else:
        facts = {"t_plus_2_vs_t_plus_1_open_fraction": _summary([r["open_difference_fraction"] for r in observations]),
                 "t_plus_2_minus_t_plus_1_open_cny": _summary([r["open_difference_cny"] for r in observations]),
                 "gap_reference_exceedance_pairs": sum(
                     abs(r["next_open_gap_fraction"]) >= OPEN_GAP_BOUNDARY
                     or abs(r["delayed_open_gap_fraction"]) >= OPEN_GAP_BOUNDARY for r in observations),
                 "gap_reference": "fixed absolute 10% of previous raw close, not exchange reference/limit or fill eligibility",
                 "execution_constraints": "No observed spread, depth, queue, actual fills, partial fills, fees or order timestamps; no simulation performed"}
    return {"observation_count": len(observations), "unusable_context_rows": skipped,
            "statistics": facts, "observations": observations}


def build_record(repo, data_root, question):
    """Return a JSON/ResearchMemory.remember-ready dict. Never writes or runs Supervisor.

    TASKS[0:4] are A-D respectively; only 2019-2021 numeric data is analyzed.
    Invalid global consent raises before any price read. Per-symbol gaps continue.
    """
    if question not in TASKS:
        raise ValueError("question must be one of TASKS in fixed A-D order")
    task = TASKS.index(question)
    repo, data_root = Path(repo).resolve(), Path(data_root).resolve()
    consent_raw, consent = read_consent(repo / CONSENT)
    if "derived_historical_use" not in consent["permitted_purposes"]:
        raise ValueError("derived historical use is not permitted")
    sources = [{"path": str(repo / CONSENT), "sha256": hashlib.sha256(consent_raw).hexdigest()},
               {"path": str(Path(__file__).resolve()), "sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}]
    record = {"knowledge_id": question + "-v1", "question": question, "status": "INCONCLUSIVE",
        "claim": _CLAIMS[task], "source": {"artifacts": sources}, "a6_review": "REVIEW_PENDING",
        "window": list(WINDOW), "data_fields": list(_FIELDS[task]), "results": {}, "gaps": [],
        "network_calls": 0, "new_market_backtests": 0, "market_data_read": False,
        "parameters": {"volatility_lookback": VOLATILITY_LOOKBACK, "daily_volatility_boundary": VOLATILITY_STATE_BOUNDARY,
                       "absolute_gap_reference": OPEN_GAP_BOUNDARY, "tuning": "NONE; fixed before observations"},
        "alternatives": _ALTERNATIVES[task],
        "unverified_causality": "No intervention, identification, predictive validation or participant/order-flow evidence.",
        "conditions": ["Only these two frozen BaoStock raw files and the 2019-2021 development window.",
                       "Source-specific descriptive associations; no investor wealth, total-return or executable-price claim.",
                       "Row adjacency is not certified session/calendar continuity; no interpolation or imputation."],
        "falsification": ["Changed source hashes, dates, units or vendor definitions invalidate this version.",
                          "Company-action flags or verified missing-session records that remove the pattern undermine its interpretation.",
                          "Insufficient pairs, zero variance or inconsistent arithmetic defeat the corresponding statistic."],
        "trading_research_impact": [_IMPACTS[task]],
        "limitations": ["2022 remains excluded; 510500 2024-2025 quality block and all revealed-window selection bans unchanged.",
                        "No cross-source comparison, price adjustment, invented order flow, trades or performance.",
                        "Operator consent asserts local rights, not independently verified upstream licensing.",
                        "Corporate actions are not removed; no inference from raw price changes to economic wealth."],
        "recommendations": []}
    delay_candidate = False
    for code in SYMBOLS:
        try:
            bars, coverage = _load(data_root, consent, code, _FIELDS[task], sources)
        except (OSError, ValueError, UnicodeError, csv.Error) as exc:
            record["gaps"].append({"symbol": "sh." + code, "reason": str(exc), "status": "DATA_GAP"})
            continue
        observed = _observe(bars, task)
        if {"open", "close"} <= set(coverage["available_fields"]):
            delay_candidate |= any(all(bar is not None for bar in bars[i:i + 3])
                                   for i in range(len(bars) - 2))
        record["results"]["sh." + code] = {"coverage": coverage, **observed}
        if not observed["observation_count"] or coverage["invalid_rows"] or coverage["missing_fields"]:
            record["gaps"].append({"symbol": "sh." + code, "reason": "missing/invalid rows or insufficient valid context",
                                   "status": "DATA_GAP"})
    record["market_data_read"] = any("adjustment" in source for source in sources)
    total = sum(result["observation_count"] for result in record["results"].values())
    record["observed_facts"] = {"paired_observations": total,
                                "scope": "Computed daily-bar associations only; observations and per-symbol coverage in results."}
    if total:
        record["status"] = "DESCRIPTIVE_OBSERVATION"
        if task < 3 and delay_candidate:
            record["recommendations"] = [{"question": TASKS[3], "max_tasks": 1,
                "evidence": "Existing raw open/close fields and valid adjacent observations permit a bounded delay-proxy check.",
                "requires": "D rechecks its own authorization, frozen hashes and three-row context; no backtest or fill claim.",
                "stop_after": True}]
    return record
