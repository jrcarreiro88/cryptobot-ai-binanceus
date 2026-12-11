from dataclasses import dataclass
from typing import Sequence

@dataclass(frozen=True)
class Signal:
    entry_system: int | None
    entry_level: float | None
    exit_level: float | None
    n: float
    stop_distance: float

def true_ranges(candles: Sequence[Sequence[float]]) -> list[float]:
    """Candles are [timestamp, open, high, low, close, volume]."""
    out = []
    for i, c in enumerate(candles):
        high, low = float(c[2]), float(c[3])
        prev_close = float(candles[i - 1][4]) if i else float(c[4])
        out.append(max(high - low, abs(high - prev_close), abs(low - prev_close)))
    return out

def breakout_levels(closed_candles: Sequence[Sequence[float]]) -> dict[str, float]:
    """Use completed UTC daily bars only; compare live ticker to prior channel levels."""
    if len(closed_candles) < 56:
        raise ValueError("At least 56 completed daily candles are required")
    highs = [float(c[2]) for c in closed_candles]
    lows = [float(c[3]) for c in closed_candles]
    trs = true_ranges(closed_candles)
    return {
        "n": sum(trs[-20:]) / 20.0,
        "s1_entry": max(highs[-20:]),
        "s2_entry": max(highs[-55:]),
        "s1_exit": min(lows[-10:]),
        "s2_exit": min(lows[-20:]),
    }
