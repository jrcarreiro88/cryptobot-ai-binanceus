"""Deterministic, in-memory BTC/USD Spot PAPER execution.

This module deliberately has no exchange client, credentials, network access,
or order-routing dependency. It models adverse fills and fees for research only.
"""
from __future__ import annotations

from math import isfinite
from typing import Any


class PaperEngine:
    def __init__(
        self,
        *,
        initial_usd: float,
        fee_rate: float,
        slippage_rate: float,
        initial_btc: float = 0.0,
    ) -> None:
        values = (initial_usd, fee_rate, slippage_rate, initial_btc)
        if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not isfinite(v) for v in values):
            raise ValueError("balances and rates must be finite numbers")
        if initial_usd < 0 or initial_btc < 0:
            raise ValueError("initial balances cannot be negative")
        if not 0 <= fee_rate < 1 or not 0 <= slippage_rate < 1:
            raise ValueError("fee and slippage rates must be in [0, 1)")
        self.usd_balance = float(initial_usd)
        self.btc_balance = float(initial_btc)
        self.fee_rate = float(fee_rate)
        self.slippage_rate = float(slippage_rate)
        self.ledger: list[dict[str, Any]] = []
        # One immutable research event per evaluated decision, including HOLD.
        self.decision_history: list[dict[str, Any]] = []
        self._last_timestamp: int | None = None

    def process_decision(
        self,
        *,
        action: str,
        price: float,
        timestamp: int,
        quote_amount: float | None = None,
        sell_btc: float | None = None,
    ) -> dict[str, Any]:
        def reject(reason: str) -> dict[str, Any]:
            return {"status": "REJECTED", "reason": reason, "mode": "PAPER"}

        # Guard the membership test: lists/dicts and other unhashable values
        # must be rejected as malformed input, not raise TypeError.
        if not isinstance(action, str) or action not in {"BUY", "SELL", "HOLD"}:
            return reject("invalid_action")
        if isinstance(price, bool) or not isinstance(price, (int, float)) or not isfinite(price) or price <= 0:
            return reject("invalid_price")
        if isinstance(timestamp, bool) or not isinstance(timestamp, int) or timestamp < 0:
            return reject("invalid_timestamp")
        if self._last_timestamp is not None and timestamp <= self._last_timestamp:
            return reject("duplicate_or_stale_candle")
        if action == "HOLD":
            self._last_timestamp = timestamp
            return {"status": "NO_TRADE", "reason": "hold_decision", "mode": "PAPER"}
        if action == "BUY":
            if sell_btc is not None or isinstance(quote_amount, bool) or not isinstance(quote_amount, (int, float)) or not isfinite(quote_amount) or quote_amount <= 0:
                return reject("invalid_quote_amount")
            if quote_amount > self.usd_balance:
                return reject("insufficient_usd")
            fill_price = float(price) * (1 + self.slippage_rate)
            fee_usd = float(quote_amount) * self.fee_rate
            btc_delta = (float(quote_amount) - fee_usd) / fill_price
            self.usd_balance -= float(quote_amount)
            self.btc_balance += btc_delta
            result = {
                "status": "FILLED", "mode": "PAPER", "action": "BUY",
                "timestamp": timestamp, "reference_price": float(price),
                "fill_price": fill_price, "quote_spent_usd": float(quote_amount),
                "fee_usd": fee_usd, "btc_delta": btc_delta,
            }
        else:
            if quote_amount is not None or isinstance(sell_btc, bool) or not isinstance(sell_btc, (int, float)) or not isfinite(sell_btc) or sell_btc <= 0:
                return reject("invalid_sell_quantity")
            if sell_btc > self.btc_balance:
                return reject("insufficient_btc_inventory")
            fill_price = float(price) * (1 - self.slippage_rate)
            gross_usd = float(sell_btc) * fill_price
            fee_usd = gross_usd * self.fee_rate
            net_usd = gross_usd - fee_usd
            self.btc_balance -= float(sell_btc)
            self.usd_balance += net_usd
            result = {
                "status": "FILLED", "mode": "PAPER", "action": "SELL",
                "timestamp": timestamp, "reference_price": float(price),
                "fill_price": fill_price, "btc_sold": float(sell_btc),
                "gross_usd": gross_usd, "fee_usd": fee_usd,
                "net_usd": net_usd, "btc_delta": -float(sell_btc),
            }
        self._last_timestamp = timestamp
        self.ledger.append(result.copy())
        return result

    def snapshot(self, mark_price: float) -> dict[str, float | str]:
        if isinstance(mark_price, bool) or not isinstance(mark_price, (int, float)) or not isfinite(mark_price) or mark_price <= 0:
            raise ValueError("mark_price must be a positive finite number")
        equity = self.usd_balance + self.btc_balance * float(mark_price)
        return {
            "mode": "PAPER",
            "usd_balance": self.usd_balance,
            "btc_balance": self.btc_balance,
            "mark_price": float(mark_price),
            "equity_usd": equity,
        }
