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
VOLUME_MULTIPLIER = 1.0
RSI_MIN_INCLUSIVE = 50.0
RSI_MAX_INCLUSIVE = 68.0
PULLBACK_TOLERANCE = 0.0005


def signal_at(
    candles: list[list[Any]],
    indicators: dict[str, list[Any]],
    index: int,
) -> dict[str, Any] | None:
    """Return a closed-candle continuation BUY plan, or None.

    Rules follow the supplied research specification:
    - Regime: EMA9 > EMA21, close > Blue Line, and EMA9 rising.
    - Pullback: prior or current candle low touches the higher of EMA9/Blue
      Line, allowing the configured 0.05% tolerance above that support zone.
    - Confirmation: current candle closes green and above the prior candle high.
    - Momentum: 50 <= RSI(14) <= 68.
    - Volume: current volume >= SMA20 * 1.0 by default.
    - Risk: same 0.5 ATR stop, 1.0 ATR target and 50%-to-target breakeven.

    Indicator arrays are supplied by the same Pine-compatible indicator engine
    used by the control strategy, so no pandas/numpy dependency or second
    indicator implementation can cause control/variant calculation drift.
    """
    if index <= 0 or index >= len(candles):
        return None

    required = ("ema_fast", "ema_slow", "rsi", "volume_average", "atr", "mid_line", "close")
    if any(
        indicators.get(name) is None
        or len(indicators[name]) <= index
        or indicators[name][index] is None
        or indicators[name][index - 1] is None
        for name in required
    ):
        return None

    previous = index - 1
    fast = float(indicators["ema_fast"][index])
    slow = float(indicators["ema_slow"][index])
    previous_fast = float(indicators["ema_fast"][previous])
    close = float(indicators["close"][index])
    mid_line = float(indicators["mid_line"][index])
    rsi = float(indicators["rsi"][index])
    volume = float(indicators["volume"][index])
    volume_average = float(indicators["volume_average"][index])
    atr = float(indicators["atr"][index])

    current_open = float(candles[index][1])
    current_low = float(candles[index][3])
    previous_high = float(candles[previous][2])
    previous_low = float(candles[previous][3])

    trend_aligned = fast > slow and close > mid_line and fast > previous_fast
    support_zone = max(fast, mid_line) * (1.0 + PULLBACK_TOLERANCE)
    touched_support = previous_low <= support_zone or current_low <= support_zone
    bullish_resume = close > current_open and close > previous_high
    rsi_ok = RSI_MIN_INCLUSIVE <= rsi <= RSI_MAX_INCLUSIVE
    volume_ok = volume_average > 0 and volume >= volume_average * VOLUME_MULTIPLIER

    if not (trend_aligned and touched_support and bullish_resume and rsi_ok and volume_ok):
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
            "support_zone": support_zone,
            "touched_support": touched_support,
            "bullish_resume": bullish_resume,
            "rsi_ok": rsi_ok,
            "volume_ok": volume_ok,
            "volume_ratio": volume / volume_average if volume_average > 0 else None,
        },
    }
