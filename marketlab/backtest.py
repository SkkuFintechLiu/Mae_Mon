"""Single-ETF daily research baseline, not an approved trading-system rule set."""
from __future__ import annotations

from bisect import bisect_left
from datetime import date
from decimal import Decimal, localcontext
import math
from statistics import pstdev

from .corporate_actions import (scale_cash_actions_to_split_scale, validate_cash_actions,
                                validate_share_splits, verify_split_adjusted_bars)


DEFAULT_CONFIG = {
    "initial_cash": 100000.0,
    "reserve_ratio": 0.05,
    "commission_rate": 0.0003,
    "min_commission": 5.0,
    "slippage_bps": 5.0,
    "entry_lookback": 20,
    "exit_lookback": 10,
    "max_holding_days": 20,
    "lot_size": 100,
}


PERFORMANCE_PERMISSIONS = ("derived_historical_use", "source_reconciliation")


def _permission(permission: dict) -> dict:
    """Report whether the declared price-source uses allow a performance claim."""
    if not isinstance(permission, dict) or not isinstance(permission.get("granted"), list) \
            or not all(isinstance(name, str) for name in permission["granted"]):
        raise ValueError("permission must be a dict with a granted list")
    return {"performance_use_permitted": any(name in PERFORMANCE_PERMISSIONS
                                             for name in permission["granted"]),
            "granted": list(permission["granted"])}


def validate_price_basis(bars, price_basis="raw", *, allow_split_only=False):
    """Cash-account execution needs raw prices, not dividend-adjusted quotes.

    split_only (share splits divided out, dividends untouched) is accepted only where the
    caller opts in and later verifies the markers against the supplied split events.
    """
    raw = ("raw", "none", "none_requested_unverified")
    allowed = raw + (("split_only",) if allow_split_only else ())
    if price_basis not in allowed:
        raise ValueError("backtest requires raw unadjusted prices; adjusted prices can double count corporate actions")
    for bar in bars:
        if (bar.get("adjustment", "none") not in allowed
                or str(bar.get("adjustflag", "3")) != "3"):
            raise ValueError("bar adjustment conflicts with raw unadjusted price basis")


def _validate(bars: list[dict], config: dict | None, allow_split_only: bool = False) -> dict:
    if config is not None and not isinstance(config, dict):
        raise ValueError("config must be a dict or None")
    cfg = DEFAULT_CONFIG.copy()
    if config:
        if config.keys() - cfg.keys():
            raise ValueError("unknown config keys")
        cfg.update(config)
    for key, value in cfg.items():
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ValueError(f"invalid config value: {key}")
    for key in ("entry_lookback", "exit_lookback", "max_holding_days", "lot_size"):
        if not isinstance(cfg[key], int) or cfg[key] < 1:
            raise ValueError(f"{key} must be a positive integer")
    if (cfg["initial_cash"] <= 0 or not 0 <= cfg["reserve_ratio"] < 1
            or not 0 <= cfg["commission_rate"] < 1 or cfg["min_commission"] < 0
            or not 0 <= cfg["slippage_bps"] < 10000 or cfg["lot_size"] != 100):
        raise ValueError("invalid cash, reserve, costs, or ETF lot size")
    if not isinstance(bars, list):
        raise ValueError("bars must be a list")
    previous = ""
    symbols = set()
    for bar in bars:
        if not isinstance(bar, dict) or not {"date", "open", "high", "low", "close", "volume"} <= bar.keys():
            raise ValueError("each bar requires date/open/high/low/close/volume")
        validate_price_basis([bar], allow_split_only=allow_split_only)
        day = bar["date"]
        if not isinstance(day, str):
            raise ValueError("date must be ISO YYYY-MM-DD")
        try:
            parsed = date.fromisoformat(day)
        except ValueError as exc:
            raise ValueError("date must be ISO YYYY-MM-DD") from exc
        if parsed.isoformat() != day or day <= previous:
            raise ValueError("bar dates must be unique, ascending ISO dates")
        previous = day
        for key in ("open", "high", "low", "close", "volume"):
            value = bar[key]
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                raise ValueError(f"invalid bar {key}")
            if value < 0 or (key != "volume" and value == 0):
                raise ValueError(f"invalid bar {key}")
        if not bar["low"] <= min(bar["open"], bar["close"]) <= max(bar["open"], bar["close"]) <= bar["high"]:
            raise ValueError("inconsistent OHLC prices")
        if "symbol" in bar:
            if not isinstance(bar["symbol"], str) or not bar["symbol"]:
                raise ValueError("symbol must be a nonempty string")
            symbols.add(bar["symbol"])
    if len(symbols) > 1:
        raise ValueError("only one symbol is supported")
    return cfg


def _validate_entry_filters(filters: dict | None) -> dict:
    result = {"trend_lookback": 0, "volatility_lookback": 0,
              "max_annualized_volatility": None}
    if filters is None:
        return result
    if not isinstance(filters, dict) or filters.keys() - result.keys():
        raise ValueError("entry_filters must contain only supported keys")
    result.update(filters)
    trend, lookback, threshold = (result["trend_lookback"], result["volatility_lookback"],
                                  result["max_annualized_volatility"])
    if type(trend) is not int or not 0 <= trend <= 125:
        raise ValueError("trend_lookback must be an integer from 0 through 125")
    if type(lookback) is not int or not 0 <= lookback <= 125:
        raise ValueError("volatility_lookback must be an integer from 0 through 125")
    if threshold is None:
        if lookback != 0:
            raise ValueError("volatility_lookback requires a volatility threshold")
    elif (lookback < 2 or isinstance(threshold, bool) or not isinstance(threshold, (int, float))
          or not math.isfinite(threshold) or not 0 < threshold <= 3):
        raise ValueError("volatility threshold requires a 2-125 session lookback and value in (0, 3]")
    return result


def _entry_filters_pass(bars: list[dict], index: int, filters: dict) -> bool:
    period = filters["trend_lookback"]
    if period:
        if index < 2 * period - 1:
            return False
        previous = [bar["close"] for bar in bars[index - 2 * period + 1:index - period + 1]]
        recent = [bar["close"] for bar in bars[index - period + 1:index + 1]]
        if sum(recent) / period <= sum(previous) / period:
            return False
    period = filters["volatility_lookback"]
    if period:
        if index < period:
            return False
        returns = [bars[i]["close"] / bars[i - 1]["close"] - 1
                   for i in range(index - period + 1, index + 1)]
        if pstdev(returns) * math.sqrt(252) > filters["max_annualized_volatility"]:
            return False
    return True


def _can_fill_open(open_price: float, previous_bar: dict) -> bool:
    # shortcut: 10% ETF limit proxy only; use instrument rules and auction data for real fills.
    change = abs(open_price / previous_bar["close"] - 1)
    return change < 0.1 and not math.isclose(change, 0.1, rel_tol=0, abs_tol=1e-12)


def _commission(notional: float, cfg: dict) -> float:
    return max(cfg["min_commission"], notional * cfg["commission_rate"])


def run_backtest(bars: list[dict], config: dict | None = None, *,
                 actions: list[dict] | None = None, symbol: str | None = None,
                 splits: list[dict] | None = None, permission: dict | None = None,
                 entry_filters: dict | None = None, evaluation_start: str | None = None,
                  entry_signals: list[bool] | None = None,
                  exit_policy: str | None = None,
                  original_signal_indices: list[int | None] | None = None,
                  exit_signals: list[bool] | None = None,
                  close_stop_fraction: float | None = None,
                   target_weights: list[float] | None = None,
                   execution_delay: int = 1, price_basis: str = "raw") -> dict:
    """Return JSON-safe metrics/trades/equity/config/limitations without mutating inputs.

    Signals use prior bars excluding today's bar; the next supplied trading day's
    open executes them. Holding days include entry and exit sessions: schedule the
    time exit one close early, with T+1 overriding a one-session holding limit.
    Empty data stays cash. Optional cash actions require explicit event IDs, symbol,
    and ledger-ready/synthetic status; snapshots are rejected. Dividend cash is
    available before the first supplied session strictly after payment_date.
    Share splits are accepted only on split-only adjusted bars (corporate_actions.
    split_adjust_bars, price_basis="split_only"): the whole account then runs on the
    adjusted unit scale, with no unit conversion or round-up, and dividends before a split
    are scaled to that scale. Unadjusted bars plus split events are refused.
    Optional entry
    filters and evaluation_start preserve earlier bars for indicator warm-up while
    preventing entries before the evaluation window. Optional entry_signals are
    externally computed close-time decisions and replace only the breakout check;
    this engine does not prove their provenance or causal generation. Optional
    exit_signals replace the prior-low exit entirely, retaining the holding cap;
    close_stop_fraction adds an entry-price-relative close trigger in that mode.
    """
    cfg = _validate(bars, config, allow_split_only=target_weights is None)
    validate_price_basis([], price_basis, allow_split_only=target_weights is None)
    marked = [bar.get("adjustment") == "split_only" for bar in bars]
    split_only = price_basis == "split_only"
    if any(marked) != split_only or split_only and not all(marked):
        raise ValueError("price_basis and bar adjustment markers must both say split_only")
    if target_weights is not None:
        if any(value is not None for value in (
                actions, splits, entry_filters, entry_signals, exit_policy,
                original_signal_indices, exit_signals, close_stop_fraction)):
            raise ValueError("target weights cannot mix with signal or corporate-action modes")
        from .position_execution import execute_targets
        result = execute_targets(bars, cfg, target_weights, execution_delay=execution_delay,
                                 evaluation_start=evaluation_start)
        if permission is not None:
            result["permission"] = _permission(permission)
        return result
    if type(execution_delay) is not int or execution_delay != 1:
        raise ValueError("execution_delay requires target_weights")
    if entry_signals is not None and (type(entry_signals) is not list or len(entry_signals) != len(bars)
                                      or any(type(flag) is not bool for flag in entry_signals)):
        raise ValueError("entry_signals must be a Boolean list aligned exactly with bars")
    if exit_policy not in (None, "structure_failure_exit", "signal_anchored_exit_clock"):
        raise ValueError("unsupported exit policy")
    if exit_policy is None and original_signal_indices is not None:
        raise ValueError("original signal indices require an exit policy")
    if exit_policy is not None:
        if (entry_signals is None or type(original_signal_indices) is not list
                or len(original_signal_indices) != len(bars)
                or any(index is not None and (type(index) is not int or index < 0 or index > i)
                       for i, index in enumerate(original_signal_indices))
                or any(flag != (index is not None)
                       for flag, index in zip(entry_signals, original_signal_indices))
                or (exit_policy == "structure_failure_exit" and any(
                    index is not None and index < 20 for index in original_signal_indices))):
            raise ValueError("opt-in exit requires original signal indices aligned with entry signals")
    if exit_signals is not None:
        if (type(exit_signals) is not list or len(exit_signals) != len(bars)
                or any(type(flag) is not bool for flag in exit_signals)):
            raise ValueError("exit_signals must be a Boolean list aligned exactly with bars")
        if entry_signals is None or exit_policy is not None or original_signal_indices is not None:
            raise ValueError("generic exits require entry_signals and cannot mix with legacy exit policies")
    if close_stop_fraction is not None and (
            exit_signals is None or type(close_stop_fraction) not in (int, float)
            or not math.isfinite(close_stop_fraction) or not 0 < close_stop_fraction < 1):
        raise ValueError("close_stop_fraction requires generic exits and must lie strictly between 0 and 1")
    filters = _validate_entry_filters(entry_filters)
    if evaluation_start is not None:
        if not isinstance(evaluation_start, str):
            raise ValueError("evaluation_start must be ISO YYYY-MM-DD")
        try:
            if date.fromisoformat(evaluation_start).isoformat() != evaluation_start:
                raise ValueError
        except ValueError as exc:
            raise ValueError("evaluation_start must be ISO YYYY-MM-DD") from exc
        evaluation_index = bisect_left([bar["date"] for bar in bars], evaluation_start)
    else:
        evaluation_index = 0
    cash_actions = validate_cash_actions(actions, symbol, bars)
    if split_only:
        if splits is None:
            raise ValueError("split_only bars require the matching split events (an empty list if none)")
        split_events = verify_split_adjusted_bars(bars, splits, symbol)
        cash_actions = scale_cash_actions_to_split_scale(cash_actions, split_events)
    else:
        split_events = validate_share_splits(splits, symbol, bars)
        if split_events:
            # Raw prices with a split leave signals, entry cost and execution references on mixed scales.
            raise ValueError("share-split backtest blocked: position cost and signal price scales are not reconciled; "
                             "supply split_adjust_bars output with price_basis='split_only'")
    first_open = cfg["entry_lookback"] + 1
    benchmark_open = max(first_open, evaluation_index + 1)
    last = len(bars) - 1
    accounts = [
        {"cash": cfg["initial_cash"], "position": None, "trades": [], "commission": 0.0, "slippage": 0.0}
        for _ in range(2)
    ]
    equity = []
    pending = None
    skipped_entries = 0
    if cash_actions:
        for account in accounts:
            account["events"] = {}
            account["action_ledger"] = []
    if split_events:
        for account in accounts:
            account["split_ledger"] = []

    def receivables(account):
        return sum((Decimal(event["receivable"]) for event in account["events"].values()), Decimal(0))

    def advance_actions(account, day):
        for event in cash_actions:
            state = account["events"].get(event["event_id"])
            if state is None:
                continue
            if day == event["ex_date"] and state["status"] == "registered":
                state["receivable"] = state["amount"]
                state["status"] = "receivable"
                account["action_ledger"].append({**state, "date": day, "phase": "ex_date_open"})
            if day > event["payment_date"] and state["status"] == "receivable":
                account["cash"] += float(Decimal(state["receivable"]))
                state["paid"] = state["receivable"]
                state["receivable"] = "0"
                state["status"] = "paid"
                state["available_date"] = day
                account["action_ledger"].append({**state, "date": day, "phase": "post_payment_session_open"})

    def register_actions(account, day):
        for event in cash_actions:
            if day != event["registration_date"]:
                continue
            position = account["position"]
            units = position["quantity"] if position else 0
            with localcontext() as context:
                context.prec = max(28, len(event["cash_per_unit_cny"]) + len(str(units)) + 2)
                amount = Decimal(event["cash_per_unit_cny"]) * units
            if not math.isfinite(float(amount)):
                raise ValueError("cash entitlement exceeds supported account range")
            state = {
                "event_id": event["event_id"], "symbol": symbol,
                "registration_date": day, "ex_date": event["ex_date"],
                "payment_date": event["payment_date"],
                "registered_units": units, "amount": str(amount),
                "entry_date": position["entry_date"] if position else None,
                "receivable": "0", "paid": "0", "status": "registered",
            }
            account["events"][event["event_id"]] = state
            account["action_ledger"].append({**state, "date": day, "phase": "registration_close"})

    def apply_splits(account, day):
        """Record the scale change; units are already adjusted, so nothing is converted or rounded."""
        for event in split_events:
            if day != event["ex_date"]:
                continue
            position = account["position"]
            units = position["quantity"] if position else 0
            account["split_ledger"].append({
                "event_id": event["event_id"], "symbol": symbol, "ratio": event["ratio"],
                "date": day, "processing_date": event["processing_date"],
                "phase": "next_session_open", "kind": event["kind"],
                "fractional_units": event["fractional_units"], "before_units": units, "after_units": units,
                "unit_conversion": "none_account_on_split_adjusted_scale",
                "entry_date": position["entry_date"] if position else None,
            })

    def fee(notional):
        return _commission(notional, cfg)

    def buy(account, i, signal_date, reason=None):
        origin = original_signal_indices[i - 1] if exit_policy and account is accounts[0] else None
        if origin is not None and exit_policy == "signal_anchored_exit_clock":
            expiry = origin + 20
            if i + 1 > expiry or i + 1 >= last:
                return False  # no T+1-safe nonterminal exit on or before anchored expiry
        reference = bars[i]["open"]
        price = reference * (1 + cfg["slippage_bps"] / 10000)
        budget = account["cash"] * (1 - cfg["reserve_ratio"])
        quantity = int(budget / (price * cfg["lot_size"])) * cfg["lot_size"]
        while quantity and quantity * price + fee(quantity * price) > budget:
            quantity -= cfg["lot_size"]
        if not quantity:
            return False
        commission = fee(quantity * price)
        slippage = quantity * (price - reference)
        account["cash"] -= quantity * price + commission
        account["commission"] += commission
        account["slippage"] += slippage
        account["position"] = {
            "entry_index": i, "entry_date": bars[i]["date"], "entry_signal_date": signal_date,
            "entry_price": price, "entry_reference_price": reference, "quantity": quantity,
            "entry_commission": commission, "entry_slippage": slippage,
            **({"entry_reason": reason} if reason is not None else {}),
            **({"original_entry_signal_date": bars[origin]["date"],
                "_origin_index": origin,
                **({"_frozen_support": max(b["close"] for b in bars[origin - 20:origin])}
                   if exit_policy == "structure_failure_exit" else {})}
               if origin is not None else {}),
        }
        return True

    def sell(account, i, reason, signal_date, forced=False):
        position = account["position"]
        reference = bars[i]["close" if forced else "open"]
        price = reference * (1 - cfg["slippage_bps"] / 10000)
        quantity = position["quantity"]
        commission = fee(quantity * price)
        slippage = quantity * (reference - price)
        account["cash"] += quantity * price - commission
        account["commission"] += commission
        account["slippage"] += slippage
        trade = {key: value for key, value in position.items() if key != "entry_index" and not key.startswith("_")}
        trade.update({
            "exit_date": bars[i]["date"], "exit_signal_date": signal_date,
            "exit_price": price, "exit_reference_price": reference,
            "exit_commission": commission, "exit_slippage": slippage,
            "holding_days": i - position["entry_index"] + 1,
            "reason": reason, "forced_liquidation": forced,
            "total_cost": position["entry_commission"] + commission + position["entry_slippage"] + slippage,
            "net_profit": quantity * (price - position["entry_price"]) - commission - position["entry_commission"],
        })
        account["trades"].append(trade)
        account["position"] = None

    for i, bar in enumerate(bars):
        strategy, benchmark = accounts
        if cash_actions:
            for account in accounts:
                advance_actions(account, bar["date"])
        if split_events:
            for account in accounts:
                apply_splits(account, bar["date"])
        tradable = i > 0 and _can_fill_open(bar["open"], bars[i - 1])
        if pending:
            action, reason, signal_date = pending
            if action == "sell":
                if tradable and i > strategy["position"]["entry_index"]:
                    sell(strategy, i, reason, signal_date)
                    pending = None
            else:
                # Never create a final-day position requiring a T+0 terminal sale.
                if not (tradable and i < last and buy(strategy, i, signal_date, reason if entry_signals is not None else None)):
                    skipped_entries += 1
                pending = None
        if i >= benchmark_open and i < last and tradable and benchmark["position"] is None and not benchmark["trades"]:
            buy(benchmark, i, bars[benchmark_open - 1]["date"])
        if i == last:
            # Terminal liquidation is a valuation convention, not a record-date sale.
            if cash_actions:
                for account in accounts:
                    register_actions(account, bar["date"])
            for account in accounts:
                position = account["position"]
                if position and bar["volume"] > 0 and bar["high"] > bar["low"] and i > position["entry_index"]:
                    sell(account, i, "end_of_data", None, forced=True)
        elif pending is None:
            position = strategy["position"]
            if position:
                prior_low = (min(b["low"] for b in bars[i - cfg["exit_lookback"]:i])
                             if exit_signals is None and i >= cfg["exit_lookback"] else None)
                if exit_signals is not None:
                    if (close_stop_fraction is not None and
                            bar["close"] <= position["entry_price"] * (1 - close_stop_fraction)):
                        pending = ("sell", "close_stop", bar["date"])
                    elif exit_signals[i]:
                        pending = ("sell", "exit_signal", bar["date"])
                    elif i - position["entry_index"] + 1 >= max(1, cfg["max_holding_days"] - 1):
                        pending = ("sell", "max_holding_days", bar["date"])
                elif (exit_policy == "structure_failure_exit" and
                        bar["close"] < max(position["_frozen_support"], prior_low if prior_low is not None else 0)):
                    pending = ("sell", "structure_failure", bar["date"])
                elif prior_low is not None and bar["close"] < prior_low:
                    pending = ("sell", "low_exit", bar["date"])
                elif exit_policy == "signal_anchored_exit_clock":
                    if i + 1 >= position["_origin_index"] + 20:
                        pending = ("sell", "signal_anchored_expiry", bar["date"])
                elif exit_policy is None and i - position["entry_index"] + 1 >= max(1, cfg["max_holding_days"] - 1):
                    pending = ("sell", "max_holding_days", bar["date"])
            elif (i >= evaluation_index and i >= cfg["entry_lookback"]
                  and (entry_signals[i] if entry_signals is not None else
                        bar["close"] > max(b["close"] for b in bars[i - cfg["entry_lookback"]:i]))
                  and _entry_filters_pass(bars, i, filters)):
                pending = ("buy", "mechanism_signal" if entry_signals is not None else "breakout", bar["date"])
        if cash_actions and i != last:
            for account in accounts:
                register_actions(account, bar["date"])
        values = []
        for account in accounts:
            quantity = account["position"]["quantity"] if account["position"] else 0
            values.append(account["cash"] + quantity * bar["close"]
                          + (float(receivables(account)) if cash_actions else 0))
        equity.append({"date": bar["date"], "equity": values[0], "benchmark_equity": values[1],
                       "cash": strategy["cash"],
                       "quantity": strategy["position"]["quantity"] if strategy["position"] else 0})
        if cash_actions:
            equity[-1].update({
                "receivables": str(receivables(strategy)),
                "benchmark_receivables": str(receivables(benchmark)),
                "benchmark_cash": benchmark["cash"],
                "benchmark_quantity": benchmark["position"]["quantity"] if benchmark["position"] else 0,
            })
        if split_events:
            equity[-1].update({
                "strategy_units": strategy["position"]["quantity"] if strategy["position"] else 0,
                "benchmark_units": benchmark["position"]["quantity"] if benchmark["position"] else 0,
            })

    def summary(account, key):
        peak = cfg["initial_cash"]
        drawdown = 0.0
        for point in equity:
            peak = max(peak, point[key])
            drawdown = max(drawdown, 1 - point[key] / peak)
        ending = equity[-1][key] if equity else cfg["initial_cash"]
        return {
            "initial_cash": cfg["initial_cash"], "ending_equity": ending,
            "net_profit": ending - cfg["initial_cash"],
            "price_return": ending / cfg["initial_cash"] - 1,
            "total_return": ending / cfg["initial_cash"] - 1,
            "return_basis": "price_only",
            "max_drawdown": drawdown, "trade_count": len(account["trades"]),
            "total_commission": account["commission"], "total_slippage": account["slippage"],
            "total_cost": account["commission"] + account["slippage"],
            "open_quantity": account["position"]["quantity"] if account["position"] else 0,
        }

    metrics = summary(accounts[0], "equity")
    metrics["skipped_entries"] = skipped_entries
    metrics["benchmark"] = summary(accounts[1], "benchmark_equity")
    metrics["benchmark"]["trades"] = accounts[1]["trades"]
    metrics["benchmark"]["eligible_start_date"] = bars[benchmark_open]["date"] if benchmark_open < len(bars) else None
    declared = _permission(permission) if permission is not None else None
    result = {
        "metrics": metrics, "trades": accounts[0]["trades"], "equity": equity, "config": cfg,
        # Only present when a caller declares price-source permission state.
        **({"permission": declared} if permission is not None else {}),
        "limitations": [
            "New engineering research baseline, not approved original-system rules or investment advice; no optimization.",
            "One unleveraged long-only ETF; caller must supply one symbol and consistent OHLCV and dates. Unadjusted data excludes cash dividends and corporate-action adjustments, so results are price returns, not total returns.",
            "return_basis=price_only; legacy metrics.total_return is identical to price_return and excludes cash distributions and corporate actions.",
            "Entry: close above prior 20 closes; exit: close below prior 10 lows or 20 holding sessions (configurable frozen periods).",
            "Signals execute at next supplied session open; missing exchange sessions cannot be detected from bars alone.",
            "100-unit lots and T+1. Holding sessions include entry and exit dates; time exit is signalled one close early, but max_holding_days=1 exits no earlier than T+1 (two counted sessions). Blocked exits can exceed the holding limit.",
            "Open fills use only the open and prior close: openings at or beyond +/-10% are rejected on both sides (10%-limit ETF proxy, not a general market rule); entry orders cancel and exit orders retry. No same-day final OHLCV is used in open fills. Suspensions, exact rounded price limits, auction queues, depth, and partial fills are not modelled; daily bars cannot establish actual executability.",
            "Terminal close liquidation is a labelled valuation exception to next-open execution; no last-session entries. If terminal volume is zero or the bar is one-price, positions remain marked to close.",
            "Benchmark buys from the first eligible strategy execution session, same cash/reserve/lot/fees/slippage and terminal convention; pre-window cash stays idle.",
            "Commission is charged each side with a minimum; slippage is adverse each side; no ETF stamp duty, extra exchange fees, cash interest, or separate dividend cash flows.",
        ],
    }
    if exit_signals is not None:
        result["limitations"] = [item for item in result["limitations"]
                                 if not item.startswith("Entry: close above prior 20 closes;")]
        result["limitations"].append(
            "Generic close-time exit_signals replace the prior-low exit entirely; stop (if supplied) "
            "is relative to slipped entry price and has priority over exit signal and holding cap. "
            "Stops are close-triggered next-open orders, not guaranteed loss limits. "
            "External signal causality is the caller's responsibility.")
    if exit_policy is not None:
        result["limitations"] = [item for item in result["limitations"] if not item.startswith(
            ("Entry: close above prior 20 closes;", "100-unit lots and T+1. Holding sessions include"))]
        result["limitations"].append(
            "Opt-in exit policy " + exit_policy + ": supplied close-time signals, T+1, next eligible open; "
            "terminal close remains a labelled valuation exception. Internal origin/support come only from the original signal and past bars.")
    if entry_signals is not None:
        result["limitations"].append(
            "External entry_signals replace only the breakout check; caller must independently establish close-time causal provenance. Trades label entry_reason=mechanism_signal.")
    if entry_filters is not None:
        result["entry_filters"] = filters
        if filters["trend_lookback"]:
            result["limitations"].append(
                "Entry also requires the trailing trend-lookback close mean to exceed the preceding equal-length close mean.")
        if filters["max_annualized_volatility"] is not None:
            result["limitations"].append(
                "Entry also requires trailing close-to-close population volatility annualized by sqrt(252) to stay under the supplied threshold.")
    if evaluation_start is not None:
        result["evaluation_start"] = evaluation_start
        result["limitations"].append(
            "Bars before evaluation_start are indicator warm-up only; entries are blocked until that date and equity remains cash before it.")
    if split_only:
        for metric in (metrics, metrics["benchmark"]):
            metric.update({"price_basis": "split_only", "split_adjustment_applied": True,
                           "dividend_adjusted_prices": False, "not_total_return": not cash_actions})
        result["split_adjustment"] = {
            "basis": "split_only", "dividend_adjusted": False, "total_return": False,
            "split_session_execution_verified": False,
            "unit_convention": "account_on_split_adjusted_scale_no_unit_conversion",
            "fractional_rule_residue": "excluded_from_returns",
            "partition_scope": "single_simulated_partition_partitioning_out_of_scope",
            "note": "Splits divided out of prices and multiplied into volume; no dividend adjustment. "
                    "Units, lots and cash are on the adjusted scale; per-holder round-up is excluded.",
        }
    if split_events:
        metrics["splits"] = [dict(event) for event in accounts[0]["split_ledger"]]
        metrics["benchmark"]["splits"] = [dict(event) for event in accounts[1]["split_ledger"]]
        result["splits"] = split_events
        result["limitations"] = [item for item in result["limitations"]
                                 if not item.startswith("Benchmark buys")] + [
            "Benchmark buys from the first eligible strategy execution session, same cash/reserve/lot/fees/slippage and terminal convention; pre-window cash stays idle. Strategy and benchmark share the same adjusted price scale, so post-split relative performance is comparable.",
            "Split-adjusted price series (price_basis=split_only): every price before a split's ex-session is divided by the cumulative later ratio and volume multiplied; cash dividends are NOT adjusted into prices, so this is NOT total-return or dividend-adjusted data. The whole account (units, 100-unit lots, costs, signals) runs on that adjusted scale and no unit conversion happens at the split.",
            "Per-holder round-up units from the issuer's fractional rule are excluded from returns (a modelling artifact of simulated holding size, not realizable return); 100-unit lots on the adjusted scale only approximate real pre-split lots and odd-lot execution at the split session is unverified.",
            *(["share_conversion events (e.g. the 2015 reverse consolidation, ratio = new units per old unit) use the same price/ratio, volume*ratio math; the issuer's per-holder fractional truncation residue is excluded from returns like round-up gains, and frozen/unfrozen/pledged partitions are not modelled because the single simulated account holds one partition. Numeric exchange ex-right reference prices remain unverified."]
              if any(event["kind"] == "share_conversion" for event in split_events) else []),
            "Execution at the split session is NOT verified: no official ex-split reference price is used, the 10% open-fill proxy compares adjusted open to adjusted prior close, and suspension or odd-lot handling is unmodelled. The split event terms and raw_close markers are caller-supplied and not independently verified.",
        ]
    if cash_actions:
        for account, metric in zip(accounts, (metrics, metrics["benchmark"])):
            events = list(account["events"].values())
            recognized = sum((Decimal(event["amount"]) for event in events
                              if event["status"] != "registered"), Decimal(0))
            paid = sum((Decimal(event["paid"]) for event in events), Decimal(0))
            metric.pop("price_return")
            metric.update({
                "return_basis": "cash_dividend_included_single_price_source",
                "cash_dividends": str(recognized), "dividend_cash_paid": str(paid),
                "receivables": str(receivables(account)),
                "price_pnl_ex_dividends": metric["net_profit"] - float(recognized),
                "events": events, "action_ledger": account["action_ledger"],
            })
            for trade in account["trades"]:
                dividends = sum((Decimal(event["amount"]) for event in events
                                 if event["status"] != "registered"
                                 and event["entry_date"] == trade["entry_date"]), Decimal(0))
                trade.update({"price_net_profit": trade["net_profit"],
                              "cash_dividends": str(dividends),
                              "net_profit_including_dividends": trade["net_profit"] + float(dividends)})
        result["corporate_actions"] = {
            "symbol": symbol, "events": cash_actions,
            "cash_availability": "first_supplied_session_open_strictly_after_payment_date",
        }
        result["limitations"] = [item for item in result["limitations"]
                                 if not item.startswith(("One unleveraged", "return_basis=", "Commission is"))]
        result["limitations"].extend([
            "Cash dividends included using " + ("split-adjusted (dividends not adjusted)" if split_events else "raw, unadjusted")
            + " single-source prices; this is not independently price-crosschecked total-return evidence."
            + (" Per-unit cash before a split is divided by the cumulative later split ratio so entitlement equals original units x announced amount; registration on a split processing date is rejected." if split_events else " No splits are supported."),
            "Registration uses post-trade close holdings. Ex-date creates a receivable; cash becomes spendable only before the first supplied session open strictly after payment_date. This conservative modeling assumption is not verified broker availability; supplied sessions require a complete exchange calendar.",
            "Receivables survive position sales and the window end. Trade net_profit/price_net_profit exclude dividends; cash_dividends and net_profit_including_dividends report recognized entitlements separately, including payments after exit.",
            "Raw-price signals and prior-close 10% execution proxy are unchanged, not corporate-action-adjusted exchange reference prices; ex-date fills are not verified executable. Dividend tax, broker rounding, extra exchange fees and cash interest are not modeled. Dividend entitlements use Decimal; legacy cash/trade arithmetic remains floating-point.",
            "Only explicitly supplied ledger-ready or synthetic cash events are accepted, not snapshot wrappers; event completeness and evidence certification remain caller responsibilities.",
        ])
    return result
