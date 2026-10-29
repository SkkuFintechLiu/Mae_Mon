"""Fictional event-ledger exercise inspired by Pobo's multi-account callbacks.

Not a Pobo API implementation, options hedge, brokerage connection, or market simulator.
"""
from decimal import Decimal

from .synthetic_account import SyntheticRules
from .synthetic_replay import SyntheticReplay

SOURCE = ("https://github.com/qmhedging/poboquant/blob/"
          "40e6be91436ce201014c8b18e9b2fdb289205941/"
          "50ETF%E4%B8%8E%E6%9C%9F%E6%9D%83%E5%AF%B9%E5%86%B2%E7%AD%96%E7%95%A5%20"
          "50ETF%20and%20Options%20Hedging")


def verify() -> dict:
    """Test distinct fictional accounts, partial fills, recovery and locked lots."""
    rules = SyntheticRules(lot_size=1, sell_delay_sessions=1, allow_odd_lot_sell=True)
    stock = SyntheticReplay(symbol="SYNTH.STOCK", initial_cash=Decimal("100"), rules=rules)
    other = SyntheticReplay(symbol="SYNTH.OTHER", initial_cash=Decimal("100"), rules=rules)
    other_before = other.snapshot()

    def event(sequence, kind, payload):
        return {"version": 1, "sequence": sequence, "event_id": "event-" + str(sequence),
                "kind": kind, "payload": payload}

    fees = {"commission_rate": "0", "min_commission": "0", "slippage_per_unit": "0"}
    first = event(1, "create_order", {"order_id": "buy", "session": 0, "side": "buy", "units": 2})
    stock.apply(first)
    stock.apply(event(2, "accept_order", {"order_id": "buy", "session": 0, "cash_limit": "25"}))
    fill = event(3, "fill", {"fill_id": "fill-1", "order_id": "buy", "session": 1,
                              "units": 1, "unit_price": "10", "fees": fees})
    stock.apply(fill)
    if stock.snapshot()["orders"]["buy"]["status"] != "partially_filled":
        raise ValueError("partial fill not tracked")
    checkpoint = stock.export_checkpoint()
    stock = SyntheticReplay.restore(checkpoint)
    before = stock.snapshot()
    stock.apply(fill)
    if stock.snapshot() != before:
        raise ValueError("duplicate fill changed restored state")
    stock.apply(event(4, "fill", {"fill_id": "fill-2", "order_id": "buy", "session": 2,
                                   "units": 1, "unit_price": "11", "fees": fees}))
    stock.apply(event(5, "create_order", {"order_id": "sell", "session": 2, "side": "sell", "units": 2}))
    before = stock.snapshot()
    try:
        stock.apply(event(6, "accept_order", {"order_id": "sell", "session": 2, "cash_limit": None}))
    except ValueError as exc:
        if "unlocked units" not in str(exc):
            raise
    else:
        raise ValueError("same-session locked unit was accepted")
    if stock.snapshot() != before:
        raise ValueError("failed acceptance changed account")
    stock.apply(event(6, "accept_order", {"order_id": "sell", "session": 3, "cash_limit": None}))
    stock.apply(event(7, "fill", {"fill_id": "fill-3", "order_id": "sell", "session": 4,
                                   "units": 2, "unit_price": "12", "fees": fees}))
    final = stock.snapshot()
    if final["cash"] != Decimal("103") or final["units"] != 0 or other.snapshot() != other_before:
        raise ValueError("synthetic settlement or account isolation failed")
    return {"passed": True, "source": SOURCE, "synthetic_only": True, "accounts": 2,
            "checks": ["separate_account_state", "partial_fill", "checkpoint_restore",
                       "duplicate_fill_idempotency", "locked_lot_rejection", "later_sell_and_cash_identity"],
            "stock_final_cash": str(final["cash"]), "other_final_cash": str(other.snapshot()["cash"]),
            "market_backtests": 0, "external_code_executed": False, "network_calls": 0,
            "limitations": ["Fictional accounts and fills; no market data, leverage, options, or actual venue rules.",
                            "No Pobo code or APIs are executed; no profitability claim."]}


if __name__ == "__main__":
    import json
    print(json.dumps(verify(), ensure_ascii=False, indent=2))
