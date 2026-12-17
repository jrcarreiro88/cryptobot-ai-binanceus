"""FIFO metrics aggregated by fully closed entry lot."""
from __future__ import annotations
from collections import deque
from math import isfinite
from typing import Any

def realized_fifo_metrics(ledger: list[dict[str, Any]], *, initial_btc: float = 0.0,
                          initial_btc_cost_basis_usd: float | None = None) -> dict[str, Any]:
    if isinstance(initial_btc, bool) or not isinstance(initial_btc, (int, float)) or not isfinite(initial_btc) or initial_btc < 0:
        return {"status": "REJECTED", "reason": "invalid_initial_btc"}
    if not isinstance(ledger, list):
        return {"status": "REJECTED", "reason": "invalid_ledger"}
    lots: deque[list[float]] = deque()
    if initial_btc > 0:
        if isinstance(initial_btc_cost_basis_usd, bool) or not isinstance(initial_btc_cost_basis_usd, (int, float)) or not isfinite(initial_btc_cost_basis_usd) or initial_btc_cost_basis_usd < 0:
            return {"status": "UNAVAILABLE", "reason": "initial_btc_cost_basis_required"}
        lots.append([float(initial_btc), float(initial_btc_cost_basis_usd), 0.0])
    portions: list[float] = []
    closed: list[float] = []
    for fill in ledger:
        if not isinstance(fill, dict):
            return {"status": "REJECTED", "reason": "invalid_ledger_entry"}
        action = fill.get("action")
        if action == "BUY":
            qty, cost = fill.get("btc_delta"), fill.get("quote_spent_usd")
            if any(isinstance(x, bool) or not isinstance(x, (int, float)) or not isfinite(x) for x in (qty, cost)) or qty <= 0 or cost <= 0:
                return {"status": "REJECTED", "reason": "invalid_buy_fill"}
            lots.append([float(qty), float(cost), 0.0])
        elif action == "SELL":
            qty, proceeds = fill.get("btc_sold"), fill.get("net_usd")
            if any(isinstance(x, bool) or not isinstance(x, (int, float)) or not isfinite(x) for x in (qty, proceeds)) or qty <= 0 or proceeds < 0:
                return {"status": "REJECTED", "reason": "invalid_sell_fill"}
            remaining = float(qty)
            while remaining > 1e-12:
                if not lots:
                    return {"status": "REJECTED", "reason": "sell_exceeds_fifo_inventory"}
                lot_qty, lot_cost, lot_pnl = lots[0]
                matched = min(remaining, lot_qty)
                allocated_cost = lot_cost * matched / lot_qty
                allocated_proceeds = float(proceeds) * matched / float(qty)
                pnl = allocated_proceeds - allocated_cost
                portions.append(pnl)
                lot_pnl += pnl
                remaining -= matched
                lot_qty -= matched
                lot_cost -= allocated_cost
                if lot_qty <= 1e-12:
                    lots.popleft()
                    closed.append(lot_pnl)
                else:
                    lots[0] = [lot_qty, lot_cost, lot_pnl]
        else:
            return {"status": "REJECTED", "reason": "unknown_ledger_action"}
    gp = sum(x for x in portions if x > 0)
    gl = -sum(x for x in portions if x < 0)
    pf = gp / gl if gl > 0 else (float("inf") if gp > 0 else None)
    cgp = sum(x for x in closed if x > 0)
    cgl = -sum(x for x in closed if x < 0)
    cpf = cgp / cgl if cgl > 0 else (float("inf") if cgp > 0 else None)
    return {
        "status": "OK", "realized_trade_count": len(portions),
        "realized_net_pnl_usd": sum(portions), "gross_profit_usd": gp,
        "gross_loss_usd": gl, "profit_factor": pf,
        "winning_trades": sum(x > 0 for x in portions),
        "losing_trades": sum(x < 0 for x in portions),
        "closed_entry_lot_count": len(closed),
        "closed_entry_lot_net_pnl_usd": sum(closed),
        "closed_entry_lot_profit_factor": cpf,
        "closed_entry_lot_winning_count": sum(x > 0 for x in closed),
        "closed_entry_lot_losing_count": sum(x < 0 for x in closed),
        "open_btc_lots": sum(x[0] for x in lots),
    }
