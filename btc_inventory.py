"""Pure planning and reconciliation helpers for BTC-inventory spot trading.

This module intentionally contains no network calls and cannot submit live orders.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_DOWN
from typing import Iterable


ZERO = Decimal("0")


def D(value: object) -> Decimal:
    return value if isinstance(value, Decimal) else Decimal(str(value))


def floor_to_step(value: Decimal, step: Decimal) -> Decimal:
    if step <= ZERO:
        raise ValueError("step_size must be positive")
    return (value / step).to_integral_value(rounding=ROUND_DOWN) * step


@dataclass(frozen=True)
class MarketRules:
    step_size: Decimal
    min_qty: Decimal
    min_notional: Decimal
    max_qty: Decimal | None = None

    @classmethod
    def from_mapping(cls, rules: dict) -> "MarketRules":
        return cls(
            step_size=D(rules.get("market_step_size") or rules["step_size"]),
            min_qty=D(rules.get("market_min_qty") or rules["min_qty"]),
            min_notional=D(rules["min_notional"]),
            max_qty=(D(rules["market_max_qty"]) if rules.get("market_max_qty") else None),
        )


@dataclass(frozen=True)
class SellPlan:
    quantity: Decimal
    notional: Decimal
    reason: str


@dataclass(frozen=True)
class BuyPlan:
    quote_budget: Decimal
    reason: str


@dataclass(frozen=True)
class FillAccounting:
    executed_base: Decimal
    executed_quote: Decimal
    fee_base: Decimal
    fee_quote: Decimal

    @property
    def net_base(self) -> Decimal:
        return max(ZERO, self.executed_base - self.fee_base)

    @property
    def net_quote(self) -> Decimal:
        return max(ZERO, self.executed_quote - self.fee_quote)


def plan_btc_sell(*, free_btc: Decimal, locked_btc: Decimal, price: Decimal,
                  rules: MarketRules, max_notional: Decimal,
                  risk_notional: Decimal, signal: str) -> SellPlan:
    """Size a SELL from free BTC only; locked BTC is never spendable."""
    if signal != "SELL":
        return SellPlan(ZERO, ZERO, "HOLD: sinal SELL não validado")
    if price <= ZERO or free_btc <= ZERO:
        return SellPlan(ZERO, ZERO, "HOLD: BTC livre ou preço indisponível")
    if locked_btc < ZERO:
        return SellPlan(ZERO, ZERO, "HOLD: saldo bloqueado inválido")
    budget = min(max_notional, risk_notional)
    if budget <= ZERO:
        return SellPlan(ZERO, ZERO, "HOLD: limite de risco zerado")
    qty = floor_to_step(min(free_btc, budget / price), rules.step_size)
    notional = qty * price
    if qty < rules.min_qty or notional < rules.min_notional:
        return SellPlan(ZERO, ZERO, "HOLD: venda abaixo dos filtros mínimos")
    if rules.max_qty is not None and qty > rules.max_qty:
        qty = floor_to_step(rules.max_qty, rules.step_size)
        notional = qty * price
    if qty < rules.min_qty or notional < rules.min_notional:
        return SellPlan(ZERO, ZERO, "HOLD: quantidade limitada abaixo do mínimo")
    return SellPlan(qty, notional, "SELL validado; somente BTC livre")


def plan_btc_rebuy(*, free_usd: Decimal, sale_proceeds: Decimal,
                   price: Decimal, rules: MarketRules, max_notional: Decimal,
                   signal: str, quote_fee_reserve: Decimal = ZERO) -> BuyPlan:
    """Rebuy only from settled/available USD, reserving known quote fees."""
    if signal != "BUY":
        return BuyPlan(ZERO, "HOLD: sinal BUY não validado")
    if price <= ZERO:
        return BuyPlan(ZERO, "HOLD: preço indisponível")
    spendable = min(free_usd, sale_proceeds, max_notional) - max(ZERO, quote_fee_reserve)
    spendable = max(ZERO, spendable)
    if spendable < rules.min_notional:
        return BuyPlan(ZERO, "HOLD: USD livre abaixo do mínimo negociável")
    return BuyPlan(spendable, "BUY validado; limitado ao USD livre recebido/disponível")


def account_fill(order: dict, trades: Iterable[dict]) -> FillAccounting:
    """Aggregate exchange fills, preserving fee denomination."""
    rows = list(trades)
    if not rows and order.get("fills"):
        rows = order["fills"]
    if rows:
        base = sum((D(row.get("qty", "0")) for row in rows), ZERO)
        quote = sum((D(row.get("quoteQty", D(row.get("qty", "0")) * D(row.get("price", "0")))) for row in rows), ZERO)
        fee_base = sum((D(row.get("commission", "0")) for row in rows if row.get("commissionAsset") == "BTC"), ZERO)
        fee_quote = sum((D(row.get("commission", "0")) for row in rows if row.get("commissionAsset") == "USD"), ZERO)
    else:
        base = D(order.get("executedQty", "0"))
        quote = D(order.get("cummulativeQuoteQty", "0"))
        fee_base = fee_quote = ZERO
    return FillAccounting(base, quote, fee_base, fee_quote)


def reconcile_btc_inventory(*, before_free_btc: Decimal, before_free_usd: Decimal,
                            after_free_btc: Decimal, after_free_usd: Decimal,
                            expected_btc_delta: Decimal, expected_usd_delta: Decimal,
                            tolerance_btc: Decimal = Decimal("0.00000001"),
                            tolerance_usd: Decimal = Decimal("0.01")) -> tuple[bool, str]:
    """Fail closed when exchange balances differ from fill-derived expectations."""
    actual_btc = after_free_btc - before_free_btc
    actual_usd = after_free_usd - before_free_usd
    if abs(actual_btc - expected_btc_delta) > tolerance_btc:
        return False, "Divergência na reconciliação BTC; execução pausada"
    if abs(actual_usd - expected_usd_delta) > tolerance_usd:
        return False, "Divergência na reconciliação USD; execução pausada"
    return True, "Saldos reconciliados"
