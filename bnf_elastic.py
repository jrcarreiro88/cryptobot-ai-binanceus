"""BNF-inspired Bollinger 3σ mean-reversion setup.

This is an educational, conservative translation of the public video description,
not a claim to reproduce Takashi Kotegawa's private rules or historical returns.
Signals use completed OHLCV candles only. Spot SELL is an exit signal, not a short.
"""
from math import isfinite, sqrt


def _bands(values, period, deviations):
    window = [float(x) for x in values[-period:]]
    middle = sum(window) / period
    variance = sum((x - middle) ** 2 for x in window) / period
    sigma = sqrt(variance)
    return middle, middle + deviations * sigma, middle - deviations * sigma


def evaluate(closed_candles, period=20, deviations=3.0):
    """Signal only after an outside-band close is followed by confirmed re-entry."""
    rows = list(closed_candles or [])
    if period < 2 or deviations <= 0:
        raise ValueError("period must be >= 2 and deviations must be positive")
    if len(rows) < period + 1:
        return {
            "signal": "WAIT", "ready": False, "confirmed": True,
            "reason": f"BNF Elastic: needs {period + 1} closed candles; received {len(rows)}.",
        }

    normalized = []
    for row in rows:
        if len(row) < 6:
            raise ValueError("BNF Elastic requires OHLCV rows with six fields.")
        ts, open_, high, low, close, volume = row[:6]
        values = [float(open_), float(high), float(low), float(close), float(volume or 0)]
        if not all(isfinite(v) for v in values):
            raise ValueError("BNF Elastic received non-finite OHLCV values.")
        o, h, lo, c, vol = values
        if min(o, h, lo, c) <= 0 or h < max(o, c, lo) or lo > min(o, c) or vol < 0:
            raise ValueError("BNF Elastic received invalid OHLCV values.")
        normalized.append((int(ts), o, h, lo, c, vol))

    closes = [row[4] for row in normalized]
    prev_mid, prev_upper, prev_lower = _bands(closes[-period-1:-1], period, deviations)
    mid, upper, lower = _bands(closes[-period:], period, deviations)
    prev = normalized[-2]
    current = normalized[-1]
    prev_close, close = prev[4], current[4]

    was_below = prev_close < prev_lower
    was_above = prev_close > prev_upper
    reentered_from_below = was_below and close > lower
    reentered_from_above = was_above and close < upper
    bullish_confirmation = current[4] > current[1] and close > prev_close
    bearish_confirmation = current[4] < current[1] and close < prev_close

    if reentered_from_below and bullish_confirmation:
        signal = "BUY"
        reason = (
            "BNF Elastic BUY: prior candle closed below the lower 3σ band; "
            "latest closed candle re-entered the band with bullish price-action confirmation."
        )
    elif reentered_from_above and bearish_confirmation:
        signal = "SELL"
        reason = (
            "BNF Elastic SELL/exit: prior candle closed above the upper 3σ band; "
            "latest closed candle re-entered the band with bearish price-action confirmation."
        )
    else:
        signal = "WAIT"
        reason = "BNF Elastic WAIT: no confirmed 3σ excursion-and-re-entry setup."

    return {
        "signal": signal, "ready": True, "confirmed": True,
        "period": period, "deviations": deviations,
        "middle": mid, "upper": upper, "lower": lower,
        "previous_middle": prev_mid, "previous_upper": prev_upper,
        "previous_lower": prev_lower, "previous_close": prev_close,
        "close": close, "outside_lower_previous": was_below,
        "outside_upper_previous": was_above,
        "reentered_from_below": reentered_from_below,
        "reentered_from_above": reentered_from_above,
        "bullish_confirmation": bullish_confirmation,
        "bearish_confirmation": bearish_confirmation,
        "reason": reason, "candle_time": int(current[0] / 1000),
    }
