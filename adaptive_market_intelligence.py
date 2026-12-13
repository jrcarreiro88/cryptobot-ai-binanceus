"""Adaptive market-regime intelligence for the BTC/USD spot strategy.

This is a transparent, deterministic classifier (not a predictive AI model).
It uses completed OHLCV candles only and returns diagnostics suitable for
backtests and audit logs. It never creates an order by itself.
"""
from __future__ import annotations

from math import isfinite
from typing import Any


def _ema(values: list[float], period: int) -> float | None:
    if len(values) < period:
        return None
    alpha = 2.0 / (period + 1.0)
    value = sum(values[:period]) / period
    for item in values[period:]:
        value = alpha * item + (1.0 - alpha) * value
    return value


def _atr_percent(candles: list[list[Any]], period: int = 14) -> float | None:
    if len(candles) < period + 1:
        return None
    ranges = []
    for i in range(1, len(candles)):
        high, low = float(candles[i][2]), float(candles[i][3])
        previous_close = float(candles[i - 1][4])
        ranges.append(max(high - low, abs(high - previous_close), abs(low - previous_close)))
    atr = sum(ranges[-period:]) / period
    close = float(candles[-1][4])
    if close <= 0:
        return None
    return atr / close


def _efficiency_ratio(values: list[float], period: int = 20) -> float | None:
    if len(values) < period + 1:
        return None
    sample = values[-(period + 1):]
    path = sum(abs(sample[i] - sample[i - 1]) for i in range(1, len(sample)))
    if path <= 0:
        return 0.0
    return abs(sample[-1] - sample[0]) / path


def classify_market_regime(candles_5m: list[list[Any]]) -> dict[str, Any]:
    """Classify UPTREND, DOWNTREND, RANGE, TRANSITION or VOLATILE."""
    unavailable = {
        "regime": "UNAVAILABLE", "trend": "UNAVAILABLE",
        "efficiency_ratio": None, "atr_percent": None,
        "ema_fast": None, "ema_slow": None, "fast_slope": None,
        "reason": "Histórico de 5m insuficiente para classificar o regime.",
    }
    if len(candles_5m) < 30:
        return unavailable
    closes = [float(c[4]) for c in candles_5m]
    if any(not isfinite(x) or x <= 0 for x in closes):
        return {**unavailable, "reason": "Preços inválidos no histórico de 5m."}

    fast = _ema(closes, 12)
    slow = _ema(closes, 26)
    prior_fast = _ema(closes[:-5], 12)
    er = _efficiency_ratio(closes, 20)
    atr_pct = _atr_percent(candles_5m, 14)
    if None in (fast, slow, prior_fast, er, atr_pct):
        return unavailable

    slope = (fast - prior_fast) / closes[-1]
    # Extreme 5-minute volatility is a no-entry regime, not a reason to widen risk.
    if atr_pct >= 0.012:
        regime, trend, reason = "VOLATILE", "UNSTABLE", "ATR de 5m acima de 1,2%; entradas bloqueadas."
    elif er < 0.18 and abs(slope) < 0.0005:
        regime, trend, reason = "RANGE", "SIDEWAYS", "Mercado lateral sem eficiência direcional."
    elif fast > slow and slope > 0.0002 and er >= 0.25:
        regime, trend, reason = "UPTREND", "BULLISH", "Tendência curta positiva com eficiência direcional."
    elif fast < slow and slope < -0.0002 and er >= 0.25:
        regime, trend, reason = "DOWNTREND", "BEARISH", "Tendência curta negativa; compras bloqueadas."
    else:
        regime, trend, reason = "TRANSITION", "MIXED", "Regime em transição; exige confirmação reforçada."

    return {
        "regime": regime, "trend": trend,
        "efficiency_ratio": round(er, 6), "atr_percent": round(atr_pct, 6),
        "ema_fast": round(fast, 8), "ema_slow": round(slow, 8),
        "fast_slope": round(slope, 8), "reason": reason,
    }


def allow_long_entry(regime: dict[str, Any], daily_bias: str,
                     confluence_score: int, required_confluences: int) -> tuple[bool, str]:
    """Conservative regime-aware gate for spot BUY signals."""
    kind = regime.get("regime")
    if kind == "UPTREND":
        return True, "Regime comprador confirmado."
    if kind == "TRANSITION" and daily_bias == "LONG" and confluence_score >= 4:
        return True, "Transição autorizada somente com viés diário LONG e 4/4 confluências."
    if kind == "UNAVAILABLE":
        return False, "Regime de mercado indisponível; operação bloqueada por segurança."
    if kind == "VOLATILE":
        return False, "Volatilidade extrema; operação bloqueada."
    if kind == "RANGE":
        return False, "Mercado lateral; setup direcional não tem vantagem confirmada."
    if kind == "DOWNTREND":
        return False, "Tendência curta de baixa; compras bloqueadas no mercado Spot."
    return False, "Transição sem confirmação suficiente; aguardar."
