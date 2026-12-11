"""Stateful System 1 Turtle breakout filter, including short-side signals.

The original skip rule considers the prior breakout in that market regardless
of direction or whether it was traded. A breakout is a winner only when its
profitable 10-day channel exit occurs before price moves 2N against it. This
module tracks virtual long AND short S1 breakouts; the worker still executes
long-only spot trades.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Sequence


def utc_day(candle: Sequence[float]) -> str:
    return datetime.fromtimestamp(float(candle[0]) / 1000.0, tz=timezone.utc).date().isoformat()


def _n_value(candles: Sequence[Sequence[float]]) -> float:
    if len(candles) < 20:
        raise ValueError("At least 20 candles are required to calculate N")
    ranges: list[float] = []
    for i, candle in enumerate(candles):
        high, low = float(candle[2]), float(candle[3])
        previous_close = float(candles[i - 1][4]) if i else float(candle[4])
        ranges.append(max(high - low, abs(high - previous_close), abs(low - previous_close)))
    n = sum(ranges[:20]) / 20.0
    for value in ranges[20:]:
        n = (19.0 * n + value) / 20.0
    if n <= 0:
        raise ValueError("N must be positive")
    return n


def new_s1_signal(signal_day: str, entry_price: float, n: float, direction: str = "long") -> dict[str, Any]:
    if not signal_day or entry_price <= 0 or n <= 0 or direction not in {"long", "short"}:
        raise ValueError("A valid signal day, entry price, N and direction are required")
    return {
        "signal_day": signal_day,
        "last_evaluated_day": signal_day,
        "entry_price": float(entry_price),
        "n": float(n),
        "direction": direction,
    }


def _bar_result(signal: dict[str, Any], candle: Sequence[float], exit_level: float) -> bool | None:
    """Return winner/loser when a daily bar resolves the virtual breakout."""
    entry = float(signal["entry_price"])
    direction = signal.get("direction", "long")
    open_price, high, low = float(candle[1]), float(candle[2]), float(candle[3])

    # Conservative ordering when OHLC cannot tell which level traded first.
    if direction == "long":
        if low <= entry - 2.0 * float(signal["n"]):
            return False
        if low <= exit_level:
            fill = open_price if open_price <= exit_level else exit_level
            return fill > entry
    else:
        if high >= entry + 2.0 * float(signal["n"]):
            return False
        if high >= exit_level:
            fill = open_price if open_price >= exit_level else exit_level
            return fill < entry
    return None


def advance_s1_signal(
    signal: dict[str, Any],
    closed_candles: Sequence[Sequence[float]],
    current_price: float,
    current_exit_low: float,
    current_exit_high: float,
) -> tuple[dict[str, Any] | None, bool | None]:
    """Advance a virtual S1 trade; result is True=winner, False=loser, None=pending."""
    active = dict(signal)
    last_day = str(active.get("last_evaluated_day") or active["signal_day"])
    direction = active.get("direction", "long")

    for i, candle in enumerate(closed_candles):
        day = utc_day(candle)
        if day <= str(active["signal_day"]) or day <= last_day:
            continue
        if i < 10:
            active["last_evaluated_day"] = day
            last_day = day
            continue
        preceding = closed_candles[i - 10:i]
        exit_level = (min(float(x[3]) for x in preceding) if direction == "long"
                      else max(float(x[2]) for x in preceding))
        result = _bar_result(active, candle, exit_level)
        active["last_evaluated_day"] = day
        last_day = day
        if result is not None:
            return None, result

    entry = float(active["entry_price"])
    n = float(active["n"])
    if direction == "long":
        if current_price <= entry - 2.0 * n:
            return None, False
        if current_price <= current_exit_low:
            return None, current_price > entry
    else:
        if current_price >= entry + 2.0 * n:
            return None, False
        if current_price >= current_exit_high:
            return None, current_price < entry
    return active, None


def rebuild_s1_filter_state(
    closed_candles: Sequence[Sequence[float]], tick_size: float
) -> dict[str, Any]:
    """Reconstruct the latest S1 breakout outcome during first-run migration.

    The prior breakout direction is irrelevant to the skip rule, so the replay
    tracks both upside and downside 20-day breakouts. If one daily bar breaches
    both channels and its open does not reveal which side broke first, it is
    ignored as ambiguous. A bar resolving a prior virtual trade cannot also
    start a fresh signal; that sequencing is unknown from daily OHLC.
    """
    if tick_size <= 0:
        raise ValueError("tick_size must be positive")
    active: dict[str, Any] | None = None
    last_winner: bool | None = None
    last_signal_day: str | None = None

    for i in range(20, len(closed_candles)):
        candle = closed_candles[i]
        day = utc_day(candle)
        resolved_today = False

        if active is not None:
            preceding = closed_candles[i - 10:i]
            direction = active.get("direction", "long")
            exit_level = (min(float(x[3]) for x in preceding) if direction == "long"
                          else max(float(x[2]) for x in preceding))
            result = _bar_result(active, candle, exit_level)
            active["last_evaluated_day"] = day
            if result is not None:
                last_winner = result
                active = None
                resolved_today = True
            else:
                continue

        if active is None and not resolved_today:
            prior = closed_candles[i - 20:i]
            upper = max(float(x[2]) for x in prior)
            lower = min(float(x[3]) for x in prior)
            open_price, high, low = float(candle[1]), float(candle[2]), float(candle[3])
            long_hit = high > upper
            short_hit = low < lower

            direction = None
            if long_hit and short_hit:
                if open_price > upper:
                    direction = "long"
                elif open_price < lower:
                    direction = "short"
            elif long_hit:
                direction = "long"
            elif short_hit:
                direction = "short"

            if direction:
                n = _n_value(closed_candles[:i])
                if direction == "long":
                    entry = max(open_price, upper + tick_size)
                else:
                    entry = min(open_price, lower - tick_size)
                active = new_s1_signal(day, entry, n, direction)
                last_signal_day = day

    return {
        "s1_filter_version": 1,
        "s1_virtual_signal": active,
        "last_s1_breakout_winner": last_winner,
        "last_s1_signal_day": last_signal_day,
    }
