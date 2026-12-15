"""Pure pre-trade validation for an all-free-BTC market exit.

This module never submits orders. It refuses to create a partial-exit plan:
the entire free BTC balance must satisfy the exchange's market filters.
"""
from dataclasses import dataclass
from decimal import Decimal, ROUND_DOWN


@dataclass(frozen=True)
class WholeBalanceExitPlan:
    quantity: Decimal
    estimated_notional: Decimal


def _decimal(value: object, name: str) -> Decimal:
    try:
        result = Decimal(str(value))
    except Exception as exc:
        raise ValueError(f"{name} inválido") from exc
    if not result.is_finite():
        raise ValueError(f"{name} deve ser finito")
    return result


def plan_whole_free_btc_exit(
    free_btc: object,
    reference_price: object,
    rules: dict[str, object],
) -> WholeBalanceExitPlan:
    """Validate selling 100% of free BTC; reject rather than silently sell less."""
    quantity = _decimal(free_btc, "free_btc")
    price = _decimal(reference_price, "reference_price")
    step = _decimal(rules.get("market_step_size", rules.get("step_size", "0")), "market_step_size")
    minimum = _decimal(rules.get("market_min_qty", rules.get("min_qty", "0")), "market_min_qty")
    maximum = _decimal(rules.get("market_max_qty", "0"), "market_max_qty")
    min_notional = _decimal(rules.get("min_notional", "0"), "min_notional")
    max_notional = _decimal(rules.get("market_max_notional", "0") or "0", "market_max_notional")

    if quantity <= 0:
        raise ValueError("Saldo BTC livre é zero ou negativo")
    if price <= 0:
        raise ValueError("Preço de referência inválido")
    if step <= 0:
        raise ValueError("MARKET_LOT_SIZE stepSize ausente ou inválido")

    aligned = (quantity / step).to_integral_value(rounding=ROUND_DOWN) * step
    if aligned != quantity:
        raise ValueError(
            "Saldo BTC livre não está alinhado ao stepSize; venda integral bloqueada para evitar venda parcial"
        )
    if quantity < minimum:
        raise ValueError("Saldo BTC abaixo do MARKET_LOT_SIZE minQty")
    if maximum > 0 and quantity > maximum:
        raise ValueError("Saldo BTC excede MARKET_LOT_SIZE maxQty; venda integral bloqueada")

    notional = quantity * price
    if min_notional > 0 and notional < min_notional:
        raise ValueError("Valor total abaixo do mínimo negociável; venda integral bloqueada")
    if max_notional > 0 and notional > max_notional:
        raise ValueError("Valor total acima do máximo MARKET_NOTIONAL; venda integral bloqueada")

    return WholeBalanceExitPlan(quantity=quantity, estimated_notional=notional)
