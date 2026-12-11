from typing import Sequence


def true_ranges(candles: Sequence[Sequence[float]]) -> list[float]:
    """True Range for OHLCV candles [timestamp, open, high, low, close, volume]."""
    ranges = []
    for i, candle in enumerate(candles):
        high, low = float(candle[2]), float(candle[3])
        previous_close = float(candles[i - 1][4]) if i else float(candle[4])
        ranges.append(max(high - low, abs(high - previous_close), abs(low - previous_close)))
    return ranges


def breakout_levels(closed_candles: Sequence[Sequence[float]]) -> dict[str, float]:
    """Turtle Donchian levels and original Wilder-smoothed 20-day N."""
    if len(closed_candles) < 56:
        raise ValueError("At least 56 completed daily candles are required")
    highs = [float(c[2]) for c in closed_candles]
    lows = [float(c[3]) for c in closed_candles]
    ranges = true_ranges(closed_candles)
    n = sum(ranges[:20]) / 20.0
    for value in ranges[20:]:
        n = (19.0 * n + value) / 20.0
    if n <= 0:
        raise ValueError("ATR/N must be positive")
    return {
        "n": n,
        "s1_entry": max(highs[-20:]),
        "s1_short_entry": min(lows[-20:]),
        "s2_entry": max(highs[-55:]),
        "s1_exit": min(lows[-10:]),
        "s1_exit_high": max(highs[-10:]),
        "s2_exit": min(lows[-20:]),
        "s2_exit_high": max(highs[-20:]),
    }
