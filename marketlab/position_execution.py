"""Opt-in single-sleeve target execution; no market access or terminal liquidation."""
from __future__ import annotations

from datetime import date
import math
from statistics import stdev

from .backtest import _can_fill_open, _commission, _validate

PORTFOLIO_CAP = 0.30
ADJUSTMENT_BUDGET = 0.05
REBALANCE_BAND = 0.01
PARTICIPATION = 0.01


def execute_targets(bars, config, target_weights, *, execution_delay=1, evaluation_start=None):
    cfg = _validate(bars, config)
    if (type(target_weights) is not list or len(target_weights) != len(bars)
            or any(type(w) not in (int, float) or not math.isfinite(w)
                   or not 0 <= w <= PORTFOLIO_CAP for w in target_weights)):
        raise ValueError("target_weights must be finite long-only weights in [0, .30], aligned with bars")
    if type(execution_delay) is not int or execution_delay < 1:
        raise ValueError("execution_delay must be a positive session integer")
    if evaluation_start is not None:
        if (type(evaluation_start) is not str
                or date.fromisoformat(evaluation_start).isoformat() != evaluation_start):
            raise ValueError("evaluation_start must be ISO YYYY-MM-DD")
    for bar in bars:
        if "open_tradable" in bar and type(bar["open_tradable"]) is not bool:
            raise ValueError("open_tradable must be an explicitly supplied open-time Boolean")
    cash, quantity = cfg["initial_cash"], 0
    lots, fills, orders, daily = [], [], [], []
    commission = slippage = turnover = 0.0
    peak, drawdown = cash, 0.0
    for i, bar in enumerate(bars):
        reference = bar["open"]
        open_equity = cash + quantity * reference
        source = i - execution_delay
        eligible = source >= 0 and (evaluation_start is None or bars[source]["date"] >= evaluation_start)
        intended = target_weights[source] if eligible else 0.0
        exposure = quantity * reference / open_equity
        delta = intended * open_equity - quantity * reference
        side = "buy" if delta > 0 else "sell"
        status, filled = "within_band", 0
        # A zero target always attempts to flatten, even below the ordinary rebalance band.
        needed = eligible and (abs(intended - exposure) >= REBALANCE_BAND
                               or exposure > PORTFOLIO_CAP + 1e-12
                               or (intended == 0 and quantity > 0))
        if needed:
            price = reference * (1 + (1 if side == "buy" else -1) * cfg["slippage_bps"] / 10000)
            budget = open_equity * ADJUSTMENT_BUDGET
            desired = int(min(abs(delta), budget) / (price * cfg["lot_size"])) * cfg["lot_size"]
            liquidity = int(bars[i - 1]["volume"] * PARTICIPATION / cfg["lot_size"]) * cfg["lot_size"]
            desired = min(desired, liquidity)
            if side == "buy":
                # Include fees and adverse slippage in both reserve and portfolio-cap headroom.
                while desired:
                    fee = _commission(desired * price, cfg)
                    after_cash = cash - desired * price - fee
                    after_equity = after_cash + (quantity + desired) * reference
                    if (after_cash >= cfg["reserve_ratio"] * after_equity
                            and (quantity + desired) * reference <= PORTFOLIO_CAP * after_equity
                            and desired * price + fee <= budget):
                        break
                    desired -= cfg["lot_size"]
            else:
                sellable = sum(lot["quantity"] for lot in lots if lot["entry_index"] < i)
                desired = min(desired, sellable)
                if desired and desired * price < _commission(desired * price, cfg):
                    desired = 0
            if not bar.get("open_tradable", True):
                status = "open_suspension"
            elif not _can_fill_open(reference, bars[i - 1]):
                status = "gap_limit_proxy"
            elif bars[i - 1]["volume"] <= 0:
                status = "prior_liquidity_unavailable"
            elif not desired:
                status = "lot_cash_liquidity_or_t1_bound"
            else:
                filled = desired
                fee = _commission(filled * price, cfg)
                slip = filled * abs(price - reference)
                signed = filled if side == "buy" else -filled
                cash -= signed * price + fee
                quantity += signed
                commission += fee
                slippage += slip
                turnover += filled * reference / open_equity
                fill = {"date": bar["date"], "signal_date": bars[source]["date"],
                        "signal_index": source, "fill_index": i, "side": side,
                        "reason": "risk_target_adjustment", "quantity": filled,
                        "reference_price": reference, "fill_price": price,
                        "commission": fee, "slippage": slip, "total_cost": fee + slip,
                        "turnover": filled * reference / open_equity,
                        "open_equity": open_equity, "adjustment_budget": budget,
                        "cash_after": cash, "quantity_after": quantity,
                        "sellable_quantity_before": sum(lot["quantity"] for lot in lots if lot["entry_index"] < i),
                        "mfe": 0.0, "mae": 0.0, "realized_price_pnl": 0.0}
                if side == "buy":
                    lots.append({"quantity": filled, "entry_index": i, "price": price,
                                 "fill": fill, "high": price, "low": price})
                else:
                    remaining = filled
                    excursions = []
                    for lot in lots:
                        if not remaining or lot["entry_index"] >= i:
                            continue
                        take = min(remaining, lot["quantity"])
                        fill["realized_price_pnl"] += take * (price - lot["price"])
                        excursions.append((take, lot["high"] / lot["price"] - 1,
                                           lot["low"] / lot["price"] - 1))
                        lot["quantity"] -= take
                        remaining -= take
                    fill["mfe"] = sum(q * m for q, m, _ in excursions) / filled
                    fill["mae"] = sum(q * m for q, _, m in excursions) / filled
                    lots = [lot for lot in lots if lot["quantity"]]
                fills.append(fill)
                status = "filled"
        if needed:
            orders.append({"date": bar["date"], "signal_date": bars[source]["date"],
                           "target_weight": intended, "side": side, "status": status,
                           "filled_quantity": filled})
        for lot in lots:
            lot["high"] = max(lot["high"], bar["high"])
            lot["low"] = min(lot["low"], bar["low"])
            lot["fill"]["mfe"] = lot["high"] / lot["price"] - 1
            lot["fill"]["mae"] = lot["low"] / lot["price"] - 1
        equity = cash + quantity * bar["close"]
        peak = max(peak, equity)
        drawdown = max(drawdown, 1 - equity / peak)
        executed = quantity * reference / (cash + quantity * reference)
        daily.append({"date": bar["date"], "equity": equity, "cash": cash, "quantity": quantity,
                      "raw_target_weight": target_weights[i], "intended_weight": intended,
                      "executed_weight": executed, "exposure": quantity * bar["close"] / equity,
                      "passive_cap_breach": executed > PORTFOLIO_CAP + 1e-12,
                      "filled_quantity": filled, "execution_status": status})
    ending = daily[-1]["equity"] if daily else cfg["initial_cash"]
    evaluated = [p for p in daily if evaluation_start is None or p["date"] >= evaluation_start]
    mean_exposure = sum(p["exposure"] for p in evaluated) / len(evaluated) if evaluated else 0.0
    net_return = ending / cfg["initial_cash"] - 1
    returns = [p["equity"] / (daily[i - 1]["equity"] if i else cfg["initial_cash"]) - 1
               for i, p in enumerate(daily) if evaluation_start is None or p["date"] >= evaluation_start]
    annual_vol = stdev(returns) * math.sqrt(252) if len(returns) > 1 else None
    downside = math.sqrt(sum(min(0, r) ** 2 for r in returns) / len(returns)) * math.sqrt(252) if returns else None
    mean_return = sum(returns) / len(returns) if returns else None
    variation = sum(abs(p["exposure"] - evaluated[i - 1]["exposure"])
                    for i, p in enumerate(evaluated) if i)
    return {"metrics": {"initial_cash": cfg["initial_cash"], "ending_equity": ending,
                        "net_profit": ending - cfg["initial_cash"],
                        "total_return": ending / cfg["initial_cash"] - 1,
                        "max_drawdown": drawdown, "total_commission": commission,
                        "total_slippage": slippage, "total_cost": commission + slippage,
                        "turnover": turnover, "adjustment_count": len(fills),
                        "open_quantity": quantity,
                        "average_exposure": mean_exposure, "mean_exposure": mean_exposure,
                        "net_return": net_return, "annualized_volatility": annual_vol,
                        "downside_risk": downside,
                        "sharpe": mean_return * 252 / annual_vol if annual_vol else None,
                        "sortino": mean_return * 252 / downside if downside else None,
                        "position_variation": variation,
                        "nonzero_exposure_sessions": sum(p["quantity"] > 0 for p in evaluated),
                        "cost_to_initial_equity": (commission + slippage) / cfg["initial_cash"],
                        "passive_cap_breach_sessions": sum(p["passive_cap_breach"] for p in evaluated),
                        "exposure_normalized_return": net_return / mean_exposure if mean_exposure > 0 else None},
            "adjustment_fills": fills, "trades": fills, "orders": orders,
            "equity": daily, "daily": daily, "config": cfg, "execution_delay": execution_delay,
            "limitations": [
                "Single long-only sleeve only; .30 portfolio cap is aggregate here, not multiasset support.",
                "Prior-close targets execute at next supplied open (or explicit session delay); newest eligible target replaces blocked intentions. No terminal sale or leverage.",
                "100-unit lots, FIFO T+1, reserve, .05 equity per-adjustment cash/risk budget including buy commission; .01 rebalance band and 1% prior-session volume proxy.",
                "Only current open and explicitly supplied open_tradable are known at execution. Current high/low/close/volume never control open orders. Suspension must be supplied as open_tradable=false; prior zero volume also blocks. Current volume cannot prove fills.",
                "10% open-gap rejection reuses baseline proxy, not actual limits/auction/depth. Prior volume is a liquidity proxy, not a guaranteed partial fill. Missing exchange sessions are not inferable.",
                "Price gaps can breach cap/reserve passively; corrective sales remain budget/liquidity/gap constrained. Risk targets are not guaranteed realized exposure or loss limits.",
                "MFE/MAE use entry-to-observed-close bar ranges; sell fills exclude exit-session ranges. Adjustment ledger is not a round-trip trade ledger; price PnL and costs are separate. No dividends, splits, taxes or cash interest."]}
