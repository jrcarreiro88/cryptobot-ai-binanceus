"""Candle-confirmed profit runner decisions for an existing BTC spot position.

This module is deliberately execution-free: it never submits orders, uses no
fixed stop/target/trailing-price exit, and returns HOLD when evidence is weak.
Input candles must already be CLOSED and chronological.
"""
from __future__ import annotations

from dataclasses import dataclass, asdict
from typing import Any, Sequence


@dataclass
class ProfitRunnerState:
    highest_close: float | None = None
    last_bar_open_time_ms: int | None = None


def _valid_candles(candles: Sequence[Sequence[Any]]) -> list[tuple[int, float, float, float, float, float]]:
    parsed = []
    for row in candles:
        if len(row) < 6:
            raise ValueError("Cada candle precisa conter timestamp, OHLC e volume.")
        ts, o, h, low, c, v = int(row[0]), *(float(x) for x in row[1:6])
        if not all(map(lambda x: x == x and abs(x) != float("inf"), (o, h, low, c, v))):
            raise ValueError("Candle contém valor não finito.")
        if min(o, h, low, c) <= 0 or v < 0 or h < max(o, c, low) or low > min(o, c, h):
            raise ValueError("OHLCV inválido.")
        parsed.append((ts, o, h, low, c, v))
    if any(parsed[i][0] >= parsed[i + 1][0] for i in range(len(parsed) - 1)):
        raise ValueError("Candles precisam estar em ordem cronológica sem duplicatas.")
    return parsed


def evaluate_profit_runner(
    candles: Sequence[Sequence[Any]],
    state: ProfitRunnerState | dict[str, Any] | None = None,
    *,
    structure_window: int = 5,
    volume_window: int = 20,
) -> dict[str, Any]:
    """Return HOLD/SELL for an existing long, using closed-candle reversal evidence.

    A mere decline from the highest close never triggers SELL. A structural
    breakdown must be accompanied by another independent bearish confirmation,
    or at least three of five bearish signals must agree.
    """
    if structure_window < 3 or volume_window < 3:
        raise ValueError("Janelas precisam ser >= 3.")
    parsed = _valid_candles(candles)
    if state is None:
        current = ProfitRunnerState()
    elif isinstance(state, ProfitRunnerState):
        current = state
    else:
        current = ProfitRunnerState(**state)

    if parsed and current.last_bar_open_time_ms is not None and parsed[-1][0] <= current.last_bar_open_time_ms:
        return {
            "decision": "HOLD",
            "reason": "Candle repetido ou atrasado; nenhuma nova decisão será tomada.",
            "ready": False,
            "signals": {},
            "state": asdict(current),
        }

    if len(parsed) < max(volume_window + 1, structure_window + 2):
        return {
            "decision": "HOLD",
            "reason": "Histórico insuficiente para confirmar reversão; manter acompanhamento.",
            "ready": False,
            "signals": {},
            "state": asdict(current),
        }

    latest = parsed[-1]
    previous = parsed[-2]
    prior = parsed[-(structure_window + 1):-1]
    prior_volumes = [row[5] for row in parsed[-(volume_window + 1):-1]]
    ts, o, high, low, close, volume = latest
    _, po, ph, pl, pc, pv = previous

    highest = max([row[4] for row in parsed] + ([current.highest_close] if current.highest_close else []))
    current.highest_close = highest
    current.last_bar_open_time_ms = ts

    structure_break = close < min(row[3] for row in prior)
    bearish_engulfing = close < o and pc > po and o >= pc and close <= po
    lower_high_lower_low = high < ph and low < pl
    bearish_volume_expansion = close < o and volume > (sum(prior_volumes) / len(prior_volumes)) * 1.2
    three_lower_closes = parsed[-1][4] < parsed[-2][4] < parsed[-3][4]
    signals = {
        "structure_break": structure_break,
        "bearish_engulfing": bearish_engulfing,
        "lower_high_lower_low": lower_high_lower_low,
        "bearish_volume_expansion": bearish_volume_expansion,
        "three_lower_closes": three_lower_closes,
    }
    confirmations = sum(bool(value) for value in signals.values())

    # Lower-high/lower-low and three consecutive lower closes often describe
    # the same short pullback. Count them as one structural category rather
    # than two independent confirmations, so a routine pullback cannot
    # trigger a SELL merely by duplicating correlated evidence.
    independent_confirmations = sum((
        bool(structure_break),
        bool(bearish_engulfing),
        bool(lower_high_lower_low or three_lower_closes),
        bool(bearish_volume_expansion),
    ))
    confirmed = (
        (structure_break and (bearish_engulfing or bearish_volume_expansion))
        or independent_confirmations >= 3
    )

    return {
        "decision": "SELL" if confirmed else "HOLD",
        "reason": (
            "Reversão confirmada por quebra estrutural e confirmação independente."
            if confirmed else
            "Tendência ainda não apresentou confirmação suficiente de reversão; não vender apenas pela queda."
        ),
        "ready": True,
        "signals": signals,
        "bearish_confirmations": confirmations,
        "independent_bearish_confirmations": independent_confirmations,
        "highest_close": highest,
        "latest_close": close,
        "bar_open_time_ms": ts,
        "state": asdict(current),
        "policy": "Sem stop fixo, stop ATR, trailing stop ou take-profit fixo; decisão somente por candles fechados.",
    }
