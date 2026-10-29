"""Read-only, non-causal matching of frozen trade records on observed OHLC bars."""
from __future__ import annotations

from datetime import date
import json
import math


_REQUIRED = ("entry_date", "entry_signal_date", "entry_price", "entry_reference_price",
             "entry_commission", "entry_slippage", "exit_date", "exit_price",
             "exit_reference_price", "exit_commission", "exit_slippage", "quantity",
             "forced_liquidation", "net_profit", "reason", "holding_days")


def _number(value, label):
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError(f"{label} must be a finite number")
    return value


def _day(value):
    try:
        if isinstance(value, str) and date.fromisoformat(value).isoformat() == value:
            return value
    except ValueError:
        pass
    raise ValueError("dates must be ISO YYYY-MM-DD")


def _bars(bars):
    if not isinstance(bars, list) or len(bars) > 1200:
        raise ValueError("bars must be a list of at most 1200 OHLC records")
    dates = {}
    for index, bar in enumerate(bars):
        if not isinstance(bar, dict) or not {"date", "open", "high", "low", "close"} <= bar.keys():
            raise ValueError("daily OHLC bar is incomplete")
        day = _day(bar["date"])
        if dates and day <= bars[index - 1]["date"]:
            raise ValueError("bars must be sorted by distinct dates")
        dates[day] = index
        prices = [_number(bar[key], key) for key in ("open", "high", "low", "close")]
        if min(prices) <= 0 or not prices[2] <= min(prices[0], prices[3]) <= max(prices[0], prices[3]) <= prices[1]:
            raise ValueError("invalid positive OHLC range")
    return dates


def _proxy_fill(bars, index, *, entry=True):
    if index <= 0 or (entry and index >= len(bars) - 1):
        return False  # the frozen engine cancels a last-session entry
    change = abs(bars[index]["open"] / bars[index - 1]["close"] - 1)
    return change < 0.1 and not math.isclose(change, 0.1, rel_tol=0, abs_tol=1e-12)


def _trade(bars, dates, raw, side, index, symbol, scenario, fold_end):
    if not isinstance(raw, dict) or any(key not in raw for key in _REQUIRED):
        raise ValueError("closed trade record is incomplete")
    entry, exit_ = dates.get(_day(raw["entry_date"])), dates.get(_day(raw["exit_date"]))
    signal = dates.get(_day(raw["entry_signal_date"]))
    if entry is None or exit_ is None or signal is None or not signal < entry < exit_:
        raise ValueError("trade and entry signal require observed, ordered dates")
    forced = raw["forced_liquidation"]
    if type(forced) is not bool or bars[exit_]["date"] > fold_end:
        raise ValueError("trade liquidation or fold boundary is invalid")
    if (not isinstance(raw["reason"], str) or not raw["reason"]
            or (raw["reason"] == "end_of_data") != forced):
        raise ValueError("terminal liquidation flag and reason disagree")
    if type(raw["holding_days"]) is not int or raw["holding_days"] != exit_ - entry + 1:
        raise ValueError("trade holding_days disagree with observed sessions")
    quantity = raw["quantity"]
    if type(quantity) is not int or quantity <= 0:
        raise ValueError("trade quantity must be a positive integer")
    for key in _REQUIRED:
        if key not in {"entry_date", "entry_signal_date", "exit_date", "forced_liquidation", "quantity", "reason", "holding_days"}:
            _number(raw[key], key)
    entry_price, exit_price = raw["entry_price"], raw["exit_price"]
    if entry_price <= 0 or exit_price <= 0:
        raise ValueError("execution prices must be positive")
    reference_exit = bars[exit_]["close" if forced else "open"]
    if (not math.isclose(raw["entry_reference_price"], bars[entry]["open"], abs_tol=1e-9)
            or not math.isclose(raw["exit_reference_price"], reference_exit, abs_tol=1e-9)):
        raise ValueError("trade reference prices disagree with observed execution timing")
    commission = raw["entry_commission"] + raw["exit_commission"]
    slippage = raw["entry_slippage"] + raw["exit_slippage"]
    gross_reference = quantity * (raw["exit_reference_price"] - raw["entry_reference_price"])
    gross_fill = quantity * (exit_price - entry_price)
    if any(value < 0 for value in (raw["entry_commission"], raw["exit_commission"],
                                   raw["entry_slippage"], raw["exit_slippage"])):
        raise ValueError("negative transaction charges are unsupported")
    if (not math.isclose(gross_fill - commission, raw["net_profit"], abs_tol=1e-6)
            or not math.isclose(gross_reference - gross_fill, slippage, abs_tol=1e-6)):
        raise ValueError("frozen trade PnL or slippage does not reconcile")
    if "total_cost" in raw and not math.isclose(raw["total_cost"], commission + slippage, abs_tol=1e-6):
        raise ValueError("frozen trade costs do not reconcile")
    original_signal = signal - int(scenario == "entry_delay_stress")
    if original_signal < 0:
        raise ValueError("delayed entry lacks an observed original signal session")
    original_next_open = bars[original_signal + 1]["date"]
    original_proxy = original_next_open if _proxy_fill(bars, original_signal + 1) else None
    first = signal + 1
    theoretical = bars[first]["date"] if first < len(bars) and bars[first]["date"] <= fold_end else None
    proxy = next((bars[j]["date"] for j in range(first, len(bars))
                  if bars[j]["date"] <= fold_end and _proxy_fill(bars, j)), None)
    if theoretical != bars[entry]["date"] or not _proxy_fill(bars, entry):
        raise ValueError("actual entry does not follow next supplied proxy-eligible open")
    exit_signal = raw.get("exit_signal_date")
    if forced:
        if exit_signal is not None:
            raise ValueError("forced terminal close cannot have a pending exit signal")
        exit_theoretical = exit_proxy = None
    else:
        exit_signal_index = dates.get(_day(exit_signal))
        if exit_signal_index is None or not entry <= exit_signal_index < exit_:
            raise ValueError("normal exit requires an observed earlier signal")
        exit_theoretical = bars[exit_signal_index + 1]["date"]
        exit_proxy = next((bars[j]["date"] for j in range(exit_signal_index + 1, exit_ + 1)
                           if _proxy_fill(bars, j, entry=False)), None)
        if exit_proxy != bars[exit_]["date"]:
            raise ValueError("normal exit does not follow first proxy-eligible open")
    observed = bars[entry:exit_ + int(forced)]  # ordinary exit-open excludes that day's high/low
    maximum = max(raw["exit_reference_price"], *(point["high"] for point in observed))
    minimum = min(raw["exit_reference_price"], *(point["low"] for point in observed))
    return {"id": f"{side}:{index}", "source_index": index, "symbol": symbol,
            "entry_signal_date": raw["entry_signal_date"],  # scheduled close in delayed contracts
            "scheduled_entry_signal_date": raw["entry_signal_date"],
            "original_entry_signal_date": bars[original_signal]["date"],
            "first_original_signal_next_open": original_next_open,
            "first_original_proxy_executable_open": original_proxy,
            "exit_signal_date": raw.get("exit_signal_date"),
            "first_theoretical_open": theoretical, "first_proxy_executable_open": proxy,
            "first_scheduled_signal_next_open": theoretical,
            "first_scheduled_proxy_executable_open": proxy,
            "first_theoretical_exit_open": exit_theoretical, "first_proxy_executable_exit_open": exit_proxy,
            "actual_entry_date": raw["entry_date"], "actual_exit_date": raw["exit_date"],
            "entry_index": entry, "exit_index": exit_, "forced_liquidation_close": forced,
            "exit_execution_phase": "close" if forced else "open", "quantity": quantity,
            "reason": raw["reason"], "holding_days": raw["holding_days"],
            "entry_reference_price": raw["entry_reference_price"], "exit_reference_price": raw["exit_reference_price"],
            "entry_price": entry_price, "exit_price": exit_price,
            "entry_commission": raw["entry_commission"], "exit_commission": raw["exit_commission"],
            "entry_slippage": raw["entry_slippage"], "exit_slippage": raw["exit_slippage"],
            "gross_reference_price_pnl": gross_reference, "gross_fill_price_pnl": gross_fill,
            "commission": commission, "slippage": slippage, "net_price_pnl": raw["net_profit"],
            "realized_gross_reference_return": raw["exit_reference_price"] / raw["entry_reference_price"] - 1,
            "realized_net_return_on_entry_notional": raw["net_profit"] / (quantity * entry_price),
            "mfe_fraction_from_entry_fill": max(0, maximum / entry_price - 1),
            "mae_fraction_from_entry_fill": min(0, minimum / entry_price - 1),
            "mfe_mae_last_observed_date": observed[-1]["date"],
            "mfe_mae_terminal_execution_date": raw["exit_date"],
            "match_category": None, "component_id": None, "overlaps": []}


def _overlaps(left, right):
    left_end = left["exit_index"] + int(left["forced_liquidation_close"])
    right_end = right["exit_index"] + int(right["forced_liquidation_close"])
    return left["entry_index"] < right_end and right["entry_index"] < left_end


def _one_to_one(baseline, candidate):
    qb, qc = baseline["quantity"], candidate["quantity"]
    eb, ec = baseline["entry_price"], candidate["entry_price"]
    xb, xc = baseline["exit_price"], candidate["exit_price"]
    midpoint = (qb + qc) / 2
    values = {"entry_price": -midpoint * (ec - eb),
              "exit_price": midpoint * (xc - xb),
              "position_scale": (qc - qb) * ((xc - ec) + (xb - eb)) / 2,
              "commission": -(candidate["commission"] - baseline["commission"])}
    difference = candidate["net_price_pnl"] - baseline["net_price_pnl"]
    if not math.isclose(sum(values.values()), difference, rel_tol=1e-10, abs_tol=1e-6):
        raise AssertionError("one-to-one midpoint decomposition does not reconcile")
    return values


def diagnose_pair(bars: list[dict], baseline_cell: dict, candidate_cell: dict) -> dict:
    """Match frozen trades by executed holding overlap, never replay or infer causal alpha."""
    dates = _bars(bars)
    if not isinstance(baseline_cell, dict) or not isinstance(candidate_cell, dict):
        raise ValueError("baseline and candidate cells are required")
    identity = {key: baseline_cell.get(key) for key in ("symbol", "fold", "scenario")}
    if (any(not isinstance(value, str) or not value for value in identity.values())
            or any(candidate_cell.get(key) != value for key, value in identity.items())):
        raise ValueError("both cells must have identical symbol/fold/scenario")
    if any("symbol" in bar and bar["symbol"] != identity["symbol"] for bar in bars):
        raise ValueError("bars contain a different symbol")
    windows = []
    for cell in (baseline_cell, candidate_cell):
        metrics = cell.get("metrics")
        if not isinstance(metrics, dict) or not isinstance(cell.get("trades"), list):
            raise ValueError("cell requires metrics and closed trades")
        window = metrics.get("validation_window")
        if (not isinstance(window, list) or len(window) != 2
                or _day(window[0]) > _day(window[1]) or window[0][:4] != identity["fold"]):
            raise ValueError("cell validation window is missing or inconsistent")
        windows.append(window)
    if windows[0] != windows[1]:
        raise ValueError("fold observation windows must match")
    start, end = windows[0]
    observed = [i for i, bar in enumerate(bars) if start <= bar["date"] <= end]
    if not observed:
        raise ValueError("no observed sessions in fold")
    trades = {}
    for side, cell in (("baseline", baseline_cell), ("candidate", candidate_cell)):
        trades[side] = [_trade(bars, dates, row, side, i, identity["symbol"], identity["scenario"], end)
                        for i, row in enumerate(cell["trades"])]
        for trade in trades[side]:
            if trade["actual_entry_date"] < start:
                raise ValueError("entry is outside the fold")
        ordered = trades[side]
        if any(ordered[i]["entry_index"] < ordered[i - 1]["exit_index"] +
               int(ordered[i - 1]["forced_liquidation_close"]) for i in range(1, len(ordered))):
            raise ValueError("same-side trades overlap or are out of chronological order")
    left, right = trades["baseline"], trades["candidate"]
    adjacency = {item["id"]: set() for item in left + right}
    for b in left:
        for c in right:
            if _overlaps(b, c):
                adjacency[b["id"]].add(c["id"])
                adjacency[c["id"]].add(b["id"])
    by_id = {item["id"]: item for item in left + right}
    components, visited = [], set()
    buckets = {name: {"components": 0, "baseline_trades": 0, "candidate_trades": 0, "net_delta": 0.0}
               for name in ("baseline_only", "candidate_only", "both_entry_diff", "both_exit_diff",
                            "both_same", "ambiguous_multi_trade")}
    for trade in left + right:
        if trade["id"] in visited:
            continue
        pending, members = [trade["id"]], set()
        while pending:
            current = pending.pop()
            if current in members:
                continue
            members.add(current)
            pending.extend(adjacency[current] - members)
        visited.update(members)
        baseline_ids = [item["id"] for item in left if item["id"] in members]
        candidate_ids = [item["id"] for item in right if item["id"] in members]
        b_group, c_group = [by_id[k] for k in baseline_ids], [by_id[k] for k in candidate_ids]
        if not candidate_ids:
            category = "baseline_only"
        elif not baseline_ids:
            category = "candidate_only"
        elif len(baseline_ids) != 1 or len(candidate_ids) != 1:
            category = "ambiguous_multi_trade"
        elif b_group[0]["actual_entry_date"] != c_group[0]["actual_entry_date"]:
            category = "both_entry_diff"
        elif (b_group[0]["actual_exit_date"], b_group[0]["exit_execution_phase"]) != (
                c_group[0]["actual_exit_date"], c_group[0]["exit_execution_phase"]):
            category = "both_exit_diff"
        else:
            category = "both_same"
        delta = sum(row["net_price_pnl"] for row in c_group) - sum(row["net_price_pnl"] for row in b_group)
        decomposition = _one_to_one(b_group[0], c_group[0]) if len(b_group) == len(c_group) == 1 else None
        number = len(components)
        for item in b_group + c_group:
            item["match_category"], item["component_id"] = category, number
            item["overlaps"] = sorted(adjacency[item["id"]])
        common_dates = [bars[i]["date"] for i in observed
                        if any(row["entry_index"] <= i < row["exit_index"] + int(row["forced_liquidation_close"])
                               for row in b_group)
                        and any(row["entry_index"] <= i < row["exit_index"] + int(row["forced_liquidation_close"])
                                for row in c_group)]
        first, last = (dates[common_dates[0]], dates[common_dates[-1]]) if common_dates else (None, None)
        component = {"id": number, "category": category, "baseline_ids": baseline_ids,
                     "candidate_ids": candidate_ids, "net_delta": delta,
                     "unique_one_to_one": decomposition is not None,
                     "entry_dates_differ": bool(decomposition and b_group[0]["actual_entry_date"] != c_group[0]["actual_entry_date"]),
                     "exit_dates_or_phases_differ": bool(decomposition and (
                         b_group[0]["actual_exit_date"], b_group[0]["exit_execution_phase"]) != (
                         c_group[0]["actual_exit_date"], c_group[0]["exit_execution_phase"])),
                     "common_observed_exposure_dates": [bars[i]["date"] for i in observed




                         if any(row["entry_index"] <= i < row["exit_index"] + int(row["forced_liquidation_close"])
                                for row in b_group)
                         and any(row["entry_index"] <= i < row["exit_index"] + int(row["forced_liquidation_close"])
                                 for row in c_group)],
                     "common_calendar_price_interval": ({"first_date": common_dates[0], "last_date": common_dates[-1],
                         "first_open": bars[first]["open"], "last_close": bars[last]["close"],
                         "observed_price_return": bars[last]["close"] / bars[first]["open"] - 1}
                         if common_dates else None),
                     "midpoint_decomposition": decomposition}
        components.append(component)
        bucket = buckets[category]
        bucket["components"] += 1
        bucket["baseline_trades"] += len(b_group)
        bucket["candidate_trades"] += len(c_group)
        bucket["net_delta"] += delta
    if visited != set(by_id) or sum(len(row["baseline_ids"]) for row in components) != len(left) or sum(
            len(row["candidate_ids"]) for row in components) != len(right):
        raise AssertionError("trade coverage failed")
    exposure = []
    for index in observed:
        active = {side: any(row["entry_index"] <= index < row["exit_index"] + int(row["forced_liquidation_close"])
                            for row in group) for side, group in trades.items()}
        exposure.append({"date": bars[index]["date"], **active,
                         "state": "both" if all(active.values()) else (
                             "both_flat" if not any(active.values()) else
                             "baseline_only" if active["baseline"] else "candidate_only")})
    sums = {side: sum(row["net_price_pnl"] for row in group) for side, group in trades.items()}
    net_delta = sums["candidate"] - sums["baseline"]
    if not math.isclose(sum(row["net_delta"] for row in components), net_delta, abs_tol=1e-6):
        raise AssertionError("total trade PnL difference failed to reconcile")
    fold = {}
    for side, cell in (("baseline", baseline_cell), ("candidate", candidate_cell)):
        metric = cell["metrics"]
        initial_cash = _number(cell.get("initial_cash", 100000.0), "initial_cash")
        if initial_cash <= 0:
            raise ValueError("initial_cash must be positive")
        price_return = _number(metric.get("price_return"), "price_return")
        result_pnl = initial_cash * price_return
        for key in ("max_drawdown", "total_cost"):
            if metric.get(key) is not None:
                _number(metric[key], key)
        fold[side] = {"price_return": price_return, "initial_cash_assumed": initial_cash,
                      "price_equity_pnl": result_pnl, "realized_closed_trade_pnl": sums[side],
                      "open_or_unexplained_equity_residual": result_pnl - sums[side],
                      "max_drawdown": metric.get("max_drawdown"), "total_cost": metric.get("total_cost"),
                      "round_trips": len(trades[side])}
    fold_delta = fold["candidate"]["price_equity_pnl"] - fold["baseline"]["price_equity_pnl"]
    residual_delta = (fold["candidate"]["open_or_unexplained_equity_residual"] -
                      fold["baseline"]["open_or_unexplained_equity_residual"])
    if not math.isclose(fold_delta, net_delta + residual_delta, rel_tol=1e-10, abs_tol=1e-6):
        raise AssertionError("fold equity difference failed to reconcile")
    result = {"identity": {**identity, "window": windows[0]}, "trades": trades,
            "overlap_components": components, "buckets": buckets,
            "exposure": {"observed_sessions": len(exposure), "sessions": exposure,
                         "both_flat_observed_dates": [row["date"] for row in exposure if row["state"] == "both_flat"],
                         "session_counts": {state: sum(row["state"] == state for row in exposure)
                                            for state in ("both", "baseline_only", "candidate_only", "both_flat")}},
            "reconciliation": {"baseline_realized": sums["baseline"], "candidate_realized": sums["candidate"],
                               "net_delta": net_delta, "component_delta": sum(row["net_delta"] for row in components),
                               "fold_price_equity_delta": fold["candidate"]["price_equity_pnl"] - fold["baseline"]["price_equity_pnl"],
                               "fold_residual_delta": fold["candidate"]["open_or_unexplained_equity_residual"] -
                                                      fold["baseline"]["open_or_unexplained_equity_residual"],
                               "closed_trade_coverage": len(left) + len(right)},
            "fold_comparison": fold,
            "limitations": ["Matched components indicate overlapping executed exposure, not unique causal trade attribution.",
                            "One-to-one midpoint components are accounting identities, not causal entry/exit effects.",
                            "Ambiguous multi-trade components report only net delta; no forced one-to-one match.",
                            "Proxy executable open checks only next-open versus previous close; an actual canceled buy is not retried.",
                            "In delayed scenarios entry_signal_date is the scheduled close; original_entry_signal_date is one supplied session earlier.",
                            "MFE/MAE include the exit execution reference, but not intraday high/low after an ordinary exit open.",
                            "Both-flat dates are observed sessions without exposure, not hypothetical missed future returns.",
                            "Fold equity minus closed-trade PnL includes open positions or other unreconciled effects; initial cash defaults to the frozen engine's 100000."]}
    try:
        json.dumps(result, allow_nan=False)
    except (ValueError, OverflowError) as exc:
        raise ValueError("attribution contains a nonfinite result") from exc
    return result
