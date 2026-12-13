"""Research-only PINE_TREND_CONT signal variant for historical BTCUSD tests.

This module is intentionally not imported by live_trader.py. It is evaluated
only by backtest_intraday.py beside the unchanged original Pine strategy.
"""
from __future__ import annotations

from typing import Any

from pine_scalping_strategy import (
    BREAKEVEN_TARGET_FRACTION,
    STOP_ATR_MULTIPLIER,
    TARGET_ATR_MULTIPLIER,
)

STRATEGY_ID = "PINE_TREND_CONT"
VOLUME_MULTIPLIER = 1.05
RSI_MIN_EXCLUSIVE = 52.0
RSI_MAX_EXCLUSIVE = 68.0
PULLBACK_TOLERANCE = 0.0005


def signal_at(
    candles: list[list[Any]],
    indicators: dict[str, list[Any]],
    index: int,
) -> dict[str, Any] | None:
    """Return a closed-candle continuation BUY plan, or None.

    Rules:
    - Current trend regime: EMA9 > EMA21, close > Blue Line, and EMA9 rising.
    - Previous candle retests EMA9 or Blue Line within the stated 0.05% tolerance.
    - Current candle is bullish and closes above the previous candle's high.
    - 52 < RSI < 68 and volume > SMA20 * 1.05.
    - Stop/target/breakeven distances match the original Pine strategy (0.5/1.0 ATR).
    """
    if index <= 0 or index >= len(candles):
        return None

    required = ("ema_fast", "ema_slow", "rsi", "volume_average", "atr", "mid_line", "close")
    if any(indicators.get(name) is None or indicators[name][index] is None
           or indicators[name][index - 1] is None for name in required):
        return None

    previous = index - 1
    fast = float(indicators["ema_fast"][index])
    slow = float(indicators["ema_slow"][index])
    previous_fast = float(indicators["ema_fast"][previous])
    close = float(indicators["close"][index])
    previous_close = float(indicators["close"][previous])
    mid_line = float(indicators["mid_line"][index])
    previous_mid_line = float(indicators["mid_line"][previous])
    rsi = float(indicators["rsi"][index])
    volume = float(indicators["volume"][index])
    volume_average = float(indicators["volume_average"][index])
    atr = float(indicators["atr"][index])

    current_open = float(candles[index][1])
    previous_high = float(candles[previous][2])
    previous_low = float(candles[previous][3])

    trend_aligned = fast > slow and close > mid_line and fast > previous_fast
    pullback_to_ema = previous_low <= previous_fast * (1.0 + PULLBACK_TOLERANCE)
    pullback_to_midline = previous_low <= previous_mid_line * (1.0 + PULLBACK_TOLERANCE)
    pullback_reclaim = pullback_to_ema or pullback_to_midline
    bullish_confirmation = close > current_open and close > previous_high
    momentum_ok = RSI_MIN_EXCLUSIVE < rsi < RSI_MAX_EXCLUSIVE
    volume_ok = volume_average > 0 and volume > volume_average * VOLUME_MULTIPLIER

    if not (trend_aligned and pullback_reclaim and bullish_confirmation and momentum_ok and volume_ok):
        return None
    if atr <= 0:
        return None

    stop = close - atr * STOP_ATR_MULTIPLIER
    target = close + atr * TARGET_ATR_MULTIPLIER
    return {
        "signal_bar": index,
        "signal_time": int(candles[index][0]),
        "reference_entry": close,
        "stop": stop,
        "target": target,
        "breakeven_trigger": close + (target - close) * BREAKEVEN_TARGET_FRACTION,
        "atr": atr,
        "mid_line": mid_line,
        "setup_type": "PULLBACK_CONTINUATION",
        "strategy": STRATEGY_ID,
        "diagnostics": {
            "trend_aligned": trend_aligned,
            "pullback_to_ema": pullback_to_ema,
            "pullback_to_midline": pullback_to_midline,
            "bullish_confirmation": bullish_confirmation,
            "momentum_ok": momentum_ok,
            "volume_ok": volume_ok,
            "volume_ratio": volume / volume_average if volume_average > 0 else None,
        },
    }
