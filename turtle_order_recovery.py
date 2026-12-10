"""Fail-closed order-state reconciliation primitives for the Turtle executor.

The caller must fetch the exchange order by persisted exchange/client order ID,
then pass the CCXT-normalized snapshot here. A missing/ambiguous order is never
treated as a rejection and never authorizes an automatic resubmission.
"""


def reconcile_order_snapshot(pending, order):
    if not pending:
        return {"action": "NO_PENDING", "pending": None, "fill_delta": 0.0, "terminal": True}
    if not order:
        return {"action": "KEEP_PENDING", "pending": dict(pending),
                "fill_delta": 0.0, "terminal": False, "reason": "Order not found; do not retry."}

    expected_symbol = pending.get("symbol")
    actual_symbol = order.get("symbol")
    if expected_symbol and actual_symbol and expected_symbol != actual_symbol:
        raise ValueError("Recovered order symbol does not match persisted intent.")
    expected_side = str(pending.get("side") or "").lower()
    actual_side = str(order.get("side") or "").lower()
    if expected_side and actual_side and expected_side != actual_side:
        raise ValueError("Recovered order side does not match persisted intent.")

    expected_id = str(pending.get("order_id") or pending.get("client_order_id") or "")
    actual_id = str(order.get("id") or order.get("clientOrderId") or "")
    if expected_id and actual_id and expected_id not in {actual_id, str(order.get("id") or ""), str(order.get("clientOrderId") or "")}:
        if expected_id != str(order.get("id") or "") and expected_id != str(order.get("clientOrderId") or ""):
            raise ValueError("Recovered order ID does not match persisted intent.")

    filled = max(0.0, float(order.get("filled") or 0.0))
    applied = max(0.0, float(pending.get("applied_filled") or 0.0))
    if filled + 1e-12 < applied:
        raise ValueError("Exchange cumulative fill is lower than already reconciled fill.")
    delta = max(0.0, filled - applied)
    updated = dict(pending)
    updated["applied_filled"] = filled
    if order.get("id") is not None:
        updated["order_id"] = str(order["id"])
    status = str(order.get("status") or "unknown").lower()
    terminal = status in {"closed", "canceled", "cancelled", "expired", "rejected"}
    if terminal:
        return {"action": "APPLY_FINAL_FILL" if delta > 0 else "CLEAR_TERMINAL",
                "pending": None, "reconciled_pending": updated,
                "fill_delta": delta, "cumulative_filled": filled,
                "terminal": True, "status": status}
    return {"action": "APPLY_PARTIAL_FILL" if delta > 0 else "KEEP_PENDING",
            "pending": updated, "fill_delta": delta,
            "cumulative_filled": filled, "terminal": False, "status": status}
