"""Deterministic PAPER-only BTC/USD spot execution.

This module is intentionally disconnected from BinanceUS and performs no HTTP,
exchange, signing, or live-order operations. Prices are supplied by the caller
from a completed candle or an explicit paper fill price.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal, ROUND_DOWN
from typing import Any


def _d(value: Any, name: str) -> Decimal:
    try:
        result = Decimal(str(value))
    except Exception as exc:
        raise ValueError(f"{name} inválido") from exc
    if not result.is_finite():
        raise ValueError(f"{name} deve ser finito")
    return result


@dataclass
class PaperPortfolio:
    cash_usd: Decimal
    btc: Decimal = Decimal("0")
    fee_bps: Decimal = Decimal("20")
    slippage_bps: Decimal = Decimal("5")
    max_exposure_usd: Decimal = Decimal("20")
    daily_loss_limit_usd: Decimal = Decimal("5")
    daily_realized_pnl_usd: Decimal = Decimal("0")
    orders: list[dict[str, Any]] = field(default_factory=list)
    processed_client_ids: set[str] = field(default_factory=set)

    def __post_init__(self) -> None:
        for name in ("cash_usd", "btc", "fee_bps", "slippage_bps",
                     "max_exposure_usd", "daily_loss_limit_usd",
                     "daily_realized_pnl_usd"):
            setattr(self, name, _d(getattr(self, name), name))
        if self.cash_usd < 0 or self.btc < 0:
            raise ValueError("Saldo PAPER não pode ser negativo")
        if self.fee_bps < 0 or self.slippage_bps < 0:
            raise ValueError("Taxas e slippage não podem ser negativos")
        if self.max_exposure_usd <= 0 or self.daily_loss_limit_usd < 0:
            raise ValueError("Limites PAPER inválidos")

    def _once(self, client_order_id: str) -> None:
        if not client_order_id or client_order_id in self.processed_client_ids:
            raise ValueError("client_order_id ausente ou duplicado")

    def buy(self, quote_usd: Any, reference_price: Any, client_order_id: str) -> dict[str, Any]:
        self._once(client_order_id)
        quote = _d(quote_usd, "quote_usd")
        price = _d(reference_price, "reference_price")
        if quote <= 0 or price <= 0:
            raise ValueError("Valor e preço da compra devem ser positivos")
        if quote > self.max_exposure_usd:
            raise ValueError("Compra excede exposição máxima PAPER")
        if self.daily_realized_pnl_usd <= -self.daily_loss_limit_usd:
            raise ValueError("Limite diário de perda PAPER atingido")
        if quote > self.cash_usd:
            raise ValueError("Saldo USD PAPER insuficiente")
        fill_price = price * (Decimal("1") + self.slippage_bps / Decimal("10000"))
        fee = quote * self.fee_bps / Decimal("10000")
        spent = quote + fee
        if spent > self.cash_usd:
            raise ValueError("Saldo USD PAPER insuficiente incluindo taxa")
        qty = quote / fill_price
        self.cash_usd -= spent
        self.btc += qty
        result = {"client_order_id": client_order_id, "side": "BUY",
                  "quantity_btc": qty, "reference_price": price,
                  "fill_price": fill_price, "fee_usd": fee,
                  "quote_total_usd": spent, "status": "FILLED"}
        self.processed_client_ids.add(client_order_id)
        self.orders.append(result)
        return dict(result)

    def sell_all(self, reference_price: Any, client_order_id: str) -> dict[str, Any]:
        self._once(client_order_id)
        price = _d(reference_price, "reference_price")
        if price <= 0:
            raise ValueError("Preço de referência deve ser positivo")
        if self.btc <= 0:
            raise ValueError("Saldo BTC PAPER vazio")
        fill_price = price * (Decimal("1") - self.slippage_bps / Decimal("10000"))
        qty = self.btc
        gross = qty * fill_price
        fee = gross * self.fee_bps / Decimal("10000")
        net = gross - fee
        self.btc = Decimal("0")
        self.cash_usd += net
        result = {"client_order_id": client_order_id, "side": "SELL",
                  "quantity_btc": qty, "reference_price": price,
                  "fill_price": fill_price, "fee_usd": fee,
                  "quote_total_usd": net, "status": "FILLED"}
        self.processed_client_ids.add(client_order_id)
        self.orders.append(result)
        return dict(result)
