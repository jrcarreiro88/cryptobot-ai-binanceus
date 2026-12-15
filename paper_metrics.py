"""Realized FIFO trade statistics for the PAPER ledger."""
from __future__ import annotations

from collections import deque
from math import isfinite
from typing import Any


def realized_fifo_metrics(
    ledger: list[dict[str, Any]],
    *,
    initial_btc: float = 0.0,
    initial_btc_cost_basis_usd: float | None = None,
) -> dict[str, Any]:
    """Match SELL proceeds to BUY cost basis FIFO, including fees in net fills."""
    if isinstance(initial_btc, bool) or not isinstance(initial_btc, (int, float)) or not isfinite(initial_btc) or initial_btc < 0:
        return {"status": "REJECTED", "reason": "invalid_initial_btc"}
    lots: deque[list[float]] = deque()
    if initial_btc > 0:
        if (isinstance(initial_btc_cost_basis_usd, bool)
                or not isinstance(initial_btc_cost_basis_usd, (int, float))
                or not isfinite(initial_btc_cost_basis_usd)
                or initial_btc_cost_basis_usd < 0):
            return {"status": "UNAVAILABLE", "reason": "initial_btc_cost_basis_required"}
        lots.append([float(initial_btc), float(initial_btc_cost_basis_usd)])

    realized = []
    for fill in ledger:
        if not isinstance(fill, dict):
            return {"status": "REJECTED", "reason": "invalid_ledger_entry"}
        action = fill.get("action")
        if action == "BUY":
            qty = fill.get("btc_delta")
            cost = fill.get("quote_spent_usd")
            if any(isinstance(x, bool) or not isinstance(x, (int, float)) or not isfinite(x) for x in (qty, cost)) or qty <= 0 or cost <= 0:
                return {"status": "REJECTED", "reason": "invalid_buy_fill"}
            lots.append([float(qty), float(cost)])
        elif action == "SELL":
            qty = fill.get("btc_sold")
            proceeds = fill.get("net_usd")
            if any(isinstance(x, bool) or not isinstance(x, (int, float)) or not isfinite(x) for x in (qty, proceeds)) or qty <= 0 or proceeds < 0:
                return {"status": "REJECTED", "reason": "invalid_sell_fill"}
            remaining = float(qty)
            while remaining > 1e-12:
                if not lots:
                    return {"status": "REJECTED", "reason": "sell_exceeds_fifo_inventory"}
                lot_qty, lot_cost = lots[0]
                matched = min(remaining, lot_qty)
                allocated_cost = lot_cost * matched / lot_qty
                allocated_proceeds = float(proceeds) * matched / float(qty)
                realized.append(allocated_proceeds - allocated_cost)
                remaining -= matched
                lot_qty -= matched
                lot_cost -= allocated_cost
                if lot_qty <= 1e-12:
                    lots.popleft()
                else:
                    lots[0] = [lot_qty, lot_cost]
        else:
            return {"status": "REJECTED", "reason": "unknown_ledger_action"}

    gross_profit = sum(x for x in realized if x > 0)
    gross_loss = -sum(x for x in realized if x < 0)
    pf = gross_profit / gross_loss if gross_loss > 0 else (float("inf") if gross_profit > 0 else None)
    return {
        "status": "OK",
        "realized_trade_count": len(realized),
        "realized_net_pnl_usd": sum(realized),
        "gross_profit_usd": gross_profit,
        "gross_loss_usd": gross_loss,
        "profit_factor": pf,
        "winning_trades": sum(1 for x in realized if x > 0),
        "losing_trades": sum(1 for x in realized if x < 0),
        "open_btc_lots": sum(x[0] for x in lots),
    }
