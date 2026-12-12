"""Rule-based strategy brain for candle, trend and multi-timeframe analysis.

This module is an auditable decision-support layer, not a trained predictive model.
It consumes completed OHLCV candles and never submits orders.
"""
from __future__ import annotations

from typing import Any

# Strategy knowledge catalogue. Pattern definitions are explicit and versioned so
# later research can add evidence, conditions and test cases without hidden rules.
STRATEGY_LIBRARY = {
    "candlestick": {
        "bullish_engulfing": "Bullish body fully engulfs prior bearish body.",
        "bearish_engulfing": "Bearish body fully engulfs prior bullish body.",
        "hammer": "Small upper body with long lower wick after a decline.",
        "shooting_star": "Small lower body with long upper wick after an advance.",
        "morning_star": "Three-candle bearish-to-bullish reversal sequence.",
        "evening_star": "Three-candle bullish-to-bearish reversal sequence.",
        "doji": "Open and close are close relative to the candle range; indecision.",
        "inside_bar": "Current high and low remain inside the prior candle.",
        "bullish_marubozu": "Large bullish body with small wicks.",
        "bearish_marubozu": "Large bearish body with small wicks.",
    },
    "trend": ["EMA alignment", "EMA slope", "multi-timeframe direction"],
    "momentum": ["RSI(14)", "MACD(12,26,9) histogram direction"],
    "volume": ["current volume versus 20-candle average"],
    "risk": ["ATR percentage volatility guard", "conflicting-signal abstention"],
}
LIBRARY_VERSION = "1.0.0"


def _num(c: list[Any], i: int) -> float:
    return float(c[i])


def _ema(values: list[float], period: int) -> float | None:
    if len(values) < period:
        return None
    alpha = 2.0 / (period + 1)
    out = sum(values[:period]) / period
    for value in values[period:]:
        out = alpha * value + (1 - alpha) * out
    return out


def _rsi(values: list[float], period: int = 14) -> float | None:
    if len(values) <= period:
        return None
    changes = [values[i] - values[i - 1] for i in range(1, len(values))]
    gains = sum(max(x, 0.0) for x in changes[-period:]) / period
    losses = sum(max(-x, 0.0) for x in changes[-period:]) / period
    if losses == 0:
        return 100.0 if gains > 0 else 50.0
    rs = gains / losses
    return 100 - 100 / (1 + rs)


def _patterns(c: list[list[Any]]) -> dict[str, str]:
    if len(c) < 3:
        return {}
    a, b, x = c[-3], c[-2], c[-1]
    o, h, l, close = _num(x, 1), _num(x, 2), _num(x, 3), _num(x, 4)
    po, ph, pl, pc = _num(b, 1), _num(b, 2), _num(b, 3), _num(b, 4)
    ao, ac = _num(a, 1), _num(a, 4)
    body = abs(close - o)
    rng = max(h - l, 1e-12)
    upper, lower = h - max(o, close), min(o, close) - l
    pbody = abs(pc - po)
    found: dict[str, str] = {}
    if pc < po and close > o and o <= pc and close >= po:
        found["bullish_engulfing"] = "bullish"
    if pc > po and close < o and o >= pc and close <= po:
        found["bearish_engulfing"] = "bearish"
    if body / rng <= 0.35 and lower >= body * 2 and upper <= max(body, rng * .12):
        found["hammer"] = "bullish"
    if body / rng <= 0.35 and upper >= body * 2 and lower <= max(body, rng * .12):
        found["shooting_star"] = "bearish"
    if ac < ao and pbody <= max(abs(ac - ao) * .45, rng * .12) and close > o and close > (ao + ac) / 2:
        found["morning_star"] = "bullish"
    if ac > ao and pbody <= max(abs(ac - ao) * .45, rng * .12) and close < o and close < (ao + ac) / 2:
        found["evening_star"] = "bearish"
    if body / rng <= .08:
        found["doji"] = "neutral"
    if h < ph and l > pl:
        found["inside_bar"] = "neutral"
    if close > o and body / rng >= .85:
        found["bullish_marubozu"] = "bullish"
    if close < o and body / rng >= .85:
        found["bearish_marubozu"] = "bearish"
    return found


def _timeframe_trend(candles: list[list[Any]]) -> str:
    closes = [_num(x, 4) for x in candles]
    fast, slow = _ema(closes, 12), _ema(closes, 26)
    if fast is None or slow is None:
        return "UNAVAILABLE"
    if fast > slow and closes[-1] > fast:
        return "BULLISH"
    if fast < slow and closes[-1] < fast:
        return "BEARISH"
    return "MIXED"


def analyze_strategy_brain(candles_5m: list[list[Any]],
                           candles_15m: list[list[Any]],
                           candles_1d: list[list[Any]]) -> dict[str, Any]:
    """Return BUY/SELL/HOLD with transparent evidence and non-calibrated score."""
    result: dict[str, Any] = {
        "decision": "HOLD", "score": 0, "bullish_points": 0, "bearish_points": 0,
        "confidence": 0, "confidence_is_calibrated": False,
        "library_version": LIBRARY_VERSION, "patterns": {}, "evidence": [],
        "timeframes": {}, "reason": "Histórico insuficiente; aguardando candles fechados.",
    }
    if len(candles_5m) < 30 or len(candles_15m) < 30 or len(candles_1d) < 30:
        return result

    closes = [_num(x, 4) for x in candles_5m]
    if any(x <= 0 for x in closes):
        return {**result, "reason": "Preço inválido; decisão bloqueada."}
    patterns = _patterns(candles_5m)
    tf = {
        "5m": _timeframe_trend(candles_5m),
        "15m": _timeframe_trend(candles_15m),
        "1d": _timeframe_trend(candles_1d),
    }
    bull = bear = 0
    evidence: list[str] = []
    weights = {
        "bullish_engulfing": 18, "bearish_engulfing": 18,
        "hammer": 12, "shooting_star": 12,
        "morning_star": 16, "evening_star": 16,
        "bullish_marubozu": 10, "bearish_marubozu": 10,
    }
    for name, direction in patterns.items():
        points = weights.get(name, 0)
        if direction == "bullish":
            bull += points
            evidence.append(f"{name}: +{points} comprador")
        elif direction == "bearish":
            bear += points
            evidence.append(f"{name}: +{points} vendedor")
    for frame, weight in (("5m", 12), ("15m", 18), ("1d", 22)):
        if tf[frame] == "BULLISH":
            bull += weight
            evidence.append(f"Tendência {frame} bullish: +{weight}")
        elif tf[frame] == "BEARISH":
            bear += weight
            evidence.append(f"Tendência {frame} bearish: +{weight}")

    rsi = _rsi(closes)
    if rsi is not None:
        if 50 <= rsi <= 68:
            bull += 8
            evidence.append("RSI em zona de momentum comprador: +8")
        elif rsi < 42:
            bear += 5
            evidence.append("RSI fraco: +5 vendedor")
        elif rsi > 75:
            bear += 8
            evidence.append("RSI muito esticado; risco de correção: +8")

    volumes = [_num(x, 5) for x in candles_5m]
    avg_volume = sum(volumes[-21:-1]) / 20 if len(volumes) >= 21 else 0
    volume_ratio = volumes[-1] / avg_volume if avg_volume > 0 else None
    if volume_ratio is not None and volume_ratio >= 1.5:
        if closes[-1] > _num(candles_5m[-1], 1):
            bull += 6
            evidence.append("Volume comprador acima da média: +6")
        else:
            bear += 6
            evidence.append("Volume vendedor acima da média: +6")

    true_ranges = []
    for i in range(1, len(candles_5m[-15:])):
        row, prev = candles_5m[-15:][i], candles_5m[-15:][i - 1]
        hi, lo, pc = _num(row, 2), _num(row, 3), _num(prev, 4)
        true_ranges.append(max(hi - lo, abs(hi - pc), abs(lo - pc)))
    atr_pct = (sum(true_ranges) / len(true_ranges) / closes[-1]) if true_ranges else 0
    if atr_pct >= .012:
        return {**result, "patterns": patterns, "timeframes": tf, "rsi": rsi,
                "volume_ratio": volume_ratio, "atr_percent": atr_pct,
                "bullish_points": bull, "bearish_points": bear,
                "reason": "Volatilidade extrema; cérebro bloqueou a entrada."}

    # Score is a transparent evidence score, not a statistical probability.
    total = bull + bear
    edge = bull - bear
    confidence = round(100 * abs(edge) / max(total, 1))
    decision = "HOLD"
    if bull >= 55 and edge >= 25 and tf["15m"] == "BULLISH":
        decision = "BUY"
    elif bear >= 55 and edge <= -25:
        decision = "SELL"  # Spot: exit/avoid buying, never open a short.
    reason = {
        "BUY": "Confluência compradora suficiente; ainda exige os filtros de risco da estratégia.",
        "SELL": "Pressão vendedora dominante; em Spot significa sair/evitar compra, não vender a descoberto.",
        "HOLD": "Evidências insuficientes ou conflitantes; não operar.",
    }[decision]
    return {
        **result, "decision": decision, "score": max(bull, bear),
        "bullish_points": bull, "bearish_points": bear, "confidence": confidence,
        "patterns": patterns, "timeframes": tf, "rsi": round(rsi, 2) if rsi is not None else None,
        "volume_ratio": round(volume_ratio, 3) if volume_ratio is not None else None,
        "atr_percent": round(atr_pct, 6), "evidence": evidence, "reason": reason,
    }
