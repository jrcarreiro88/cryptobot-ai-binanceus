"""Isolated, restart-safe Binance.US Spot order executor for Turtle.

This module is intentionally not wired to production or the legacy executor.
It provides a fail-closed order lifecycle used by the Turtle live integration.
"""
import hashlib
import json
import os
import tempfile
from pathlib import Path

from turtle_exchange_filters import fetch_account_filters, validate_market_order
from turtle_order_recovery import reconcile_order_snapshot


class TurtleLiveExecutor:
    def __init__(self, exchange, state_path="/data/turtle_live_execution.json"):
        self.exchange = exchange
        self.state_path = Path(state_path)
        self.state = self._load()

    def _load(self):
        try:
            data = json.loads(self.state_path.read_text())
        except FileNotFoundError:
            data = {"version": 1, "pending_order": None, "orders": [], "base_qty": 0.0, "quote_cash": 0.0}
        if not isinstance(data, dict) or data.get("version") != 1:
            raise RuntimeError("Turtle live execution state is invalid; refusing orders.")
        return data

    def _save(self):
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_path = tempfile.mkstemp(prefix=self.state_path.name, suffix=".tmp", dir=str(self.state_path.parent))
        try:
            with os.fdopen(fd, "w") as stream:
                json.dump(self.state, stream, separators=(",", ":"), sort_keys=True)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp_path, self.state_path)
        finally:
            if os.path.exists(temp_path):
                os.unlink(temp_path)

    @staticmethod
    def client_order_id(intent, candle_id):
        raw = json.dumps({"intent": intent, "candle": int(candle_id)}, sort_keys=True, separators=(",", ":"))
        return "T" + hashlib.sha256(raw.encode()).hexdigest()[:32]

    def _lookup(self, pending):
        params = {"origClientOrderId": pending["client_order_id"]}
        try:
            return self.exchange.fetch_order(pending.get("order_id"), pending["symbol"], params)
        except Exception:
            # An exchange lookup error is ambiguous, never evidence of rejection.
            return None

    def recover_pending(self):
        pending = self.state.get("pending_order")
        if not pending:
            return {"action": "NO_PENDING"}
        order = self._lookup(pending)
        result = reconcile_order_snapshot(pending, order)
        if result["action"] == "KEEP_PENDING":
            self.state["pending_order"] = result["pending"]
            self._save()
            return result
        delta = result["fill_delta"]
        if delta:
            self._apply_fill(pending, order, delta)
            if result.get("pending") is not None:
                result["pending"]["applied_cost_usd"] = pending.get("applied_cost_usd", 0.0)
                result["pending"]["applied_fee_usd"] = pending.get("applied_fee_usd", 0.0)
        self.state["pending_order"] = result.get("pending")
        self.state.setdefault("orders", []).append({
            "client_order_id": pending["client_order_id"],
            "status": result.get("status"),
            "cumulative_filled": result.get("cumulative_filled", 0.0),
            "last_fill_delta": delta,
        })
        self.state["orders"] = self.state["orders"][-500:]
        self._save()
        return result

    def _apply_fill(self, pending, order, delta):
        # CCXT order fee/cost fields are cumulative snapshots. Apply only the
        # increase since the last persisted snapshot to avoid double accounting.
        filled_total = float(order.get("filled") or 0.0)
        average = float(order.get("average") or order.get("price") or 0)
        cumulative_cost = float(order.get("cost") or (filled_total * average))
        if average <= 0 or cumulative_cost <= 0:
            raise RuntimeError("Recovered fill has no valid cumulative cost/average price.")
        previous_cost = float(pending.get("applied_cost_usd") or 0.0)
        delta_cost = cumulative_cost - previous_cost
        if delta_cost < -1e-8:
            raise RuntimeError("Cumulative order cost moved backwards; refusing reconciliation.")
        fees = order.get("fees") or ([order["fee"]] if order.get("fee") else [])
        cumulative_fee = 0.0
        for fee in fees:
            if not fee or fee.get("cost") is None:
                continue
            currency = str(fee.get("currency") or "").upper()
            if currency != "USD":
                raise RuntimeError("Turtle cannot safely reconcile a non-USD fee currency.")
            cumulative_fee += float(fee["cost"])
        previous_fee = float(pending.get("applied_fee_usd") or 0.0)
        delta_fee = cumulative_fee - previous_fee
        if delta_fee < -1e-8:
            raise RuntimeError("Cumulative order fee moved backwards; refusing reconciliation.")
        if not fees and delta > 0:
            raise RuntimeError("Exchange did not return fee details; retrieve trade fills before reconciling.")
        side = pending["side"]
        if side == "buy":
            self.state["base_qty"] = float(self.state.get("base_qty", 0)) + delta
            self.state["quote_cash"] = float(self.state.get("quote_cash", 0)) - delta_cost - delta_fee
        elif side == "sell":
            if delta > float(self.state.get("base_qty", 0)) + 1e-12:
                raise RuntimeError("Recovered sell fill exceeds reconciled Turtle BTC inventory.")
            self.state["base_qty"] = max(0.0, float(self.state.get("base_qty", 0)) - delta)
            self.state["quote_cash"] = float(self.state.get("quote_cash", 0)) + delta_cost - delta_fee
        else:
            raise RuntimeError("Unsupported Turtle order side.")
        pending["applied_cost_usd"] = cumulative_cost
        pending["applied_fee_usd"] = cumulative_fee

    def submit_market_order(self, side, quantity, reference_price, *, candle_id, intent):
        if self.state.get("pending_order"):
            raise RuntimeError("A Turtle order is still pending reconciliation; no new order allowed.")
        side = str(side).lower()
        if side not in ("buy", "sell"):
            raise ValueError("Turtle supports Spot BUY and SELL only.")
        symbol = "BTC/USD"
        market = self.exchange.market(symbol)
        account = fetch_account_filters(self.exchange, symbol)
        validated = validate_market_order(quantity, reference_price, market, account["asset_filters"])
        if not validated["valid"]:
            raise RuntimeError("Turtle order blocked by exchange/account filters: " + ",".join(validated["reasons"]))
        amount = float(validated["quantity"])
        if side == "sell" and amount > float(self.state.get("base_qty", 0)) + 1e-12:
            raise RuntimeError("Turtle sell quantity exceeds its reconciled BTC inventory.")
        cid = self.client_order_id(intent, candle_id)
        pending = {
            "symbol": symbol, "side": side, "amount": amount,
            "client_order_id": cid, "order_id": None, "applied_filled": 0.0,
            "applied_cost_usd": 0.0, "applied_fee_usd": 0.0,
            "candle_id": int(candle_id), "intent": intent,
        }
        # Persist intent before network submission. Timeout recovery uses this ID.
        self.state["pending_order"] = pending
        self._save()
        try:
            order = self.exchange.create_order(
                symbol, "market", side, amount, None, {"newClientOrderId": cid}
            )
        except Exception:
            # Submission outcome is ambiguous. Keep the durable pending intent.
            raise
        if not isinstance(order, dict):
            raise RuntimeError("Binance.US returned an invalid order response; pending intent retained.")
        pending["order_id"] = str(order.get("id")) if order.get("id") is not None else None
        self.state["pending_order"] = pending
        self._save()
        result = reconcile_order_snapshot(pending, order)
        if result["fill_delta"]:
            self._apply_fill(pending, order, result["fill_delta"])
            if result.get("pending") is not None:
                result["pending"]["applied_cost_usd"] = pending.get("applied_cost_usd", 0.0)
                result["pending"]["applied_fee_usd"] = pending.get("applied_fee_usd", 0.0)
        self.state["pending_order"] = result.get("pending")
        self._save()
        return result
