"""Research-only guarded continuation variant; never imported by live_trader."""
from __future__ import annotations
from typing import Any
from pine_scalping_strategy import BREAKEVEN_TARGET_FRACTION, STOP_ATR_MULTIPLIER, TARGET_ATR_MULTIPLIER
from pine_trend_cont_strategy import (
    RSI_MIN_INCLUSIVE, RSI_MAX_INCLUSIVE, VOLUME_MULTIPLIER, PULLBACK_TOLERANCE,
)
STRATEGY_ID = "PINE_TREND_CONT_GUARDED"

def signal_at(candles: list[list[Any]], indicators: dict[str, list[Any]], index: int) -> dict[str, Any] | None:
    """Variant B signal plus three simultaneous prior-candle structure guards."""
    if index <= 0 or index >= len(candles):
        return None
    required = ("ema_fast", "ema_slow", "rsi", "volume_average", "atr", "mid_line", "close", "volume")
    if any(indicators.get(k) is None or len(indicators[k]) <= index or
           indicators[k][index] is None or indicators[k][index - 1] is None for k in required):
        return None
    prev, curr = index - 1, index
    curr_ema_fast = float(indicators["ema_fast"][curr])
    curr_ema_slow = float(indicators["ema_slow"][curr])
    prev_ema_fast = float(indicators["ema_fast"][prev])
    curr_mid_line = float(indicators["mid_line"][curr])
    curr_atr = float(indicators["atr"][curr])
    close = float(indicators["close"][curr])
    rsi = float(indicators["rsi"][curr])
    volume = float(indicators["volume"][curr])
    volume_average = float(indicators["volume_average"][curr])
    prev_low = float(candles[prev][3])
    prev_high = float(candles[prev][2])
    prev_close = float(candles[prev][4])
    curr_low = float(candles[curr][3])
    curr_open = float(candles[curr][1])
    previous_high = prev_high

    trend_aligned = curr_ema_fast > curr_ema_slow and close > curr_mid_line and curr_ema_fast > prev_ema_fast
    support_zone = max(curr_ema_fast, curr_mid_line) * (1.0 + PULLBACK_TOLERANCE)
    touched_support = prev_low <= support_zone or curr_low <= support_zone
    bullish_resume = close > curr_open and close > previous_high
    rsi_ok = RSI_MIN_INCLUSIVE <= rsi <= RSI_MAX_INCLUSIVE
    volume_ok = volume_average > 0 and volume >= volume_average * VOLUME_MULTIPLIER

    support_floor = min(curr_ema_slow, curr_mid_line) * (1.0 - 0.0005)
    floor_intact = prev_low >= support_floor
    structure_intact = prev_close >= curr_ema_slow and prev_close >= curr_mid_line
    volatility_controlled = (prev_high - prev_low) <= (curr_atr * 1.5)
    guarded_ok = floor_intact and structure_intact and volatility_controlled

    if not (trend_aligned and touched_support and bullish_resume and rsi_ok and volume_ok and guarded_ok):
        return None
    if curr_atr <= 0:
        return None
    stop = close - curr_atr * STOP_ATR_MULTIPLIER
    target = close + curr_atr * TARGET_ATR_MULTIPLIER
    return {
        "signal_bar": curr, "signal_time": int(candles[curr][0]),
        "reference_entry": close, "stop": stop, "target": target,
        "breakeven_trigger": close + (target - close) * BREAKEVEN_TARGET_FRACTION,
        "atr": curr_atr, "mid_line": curr_mid_line,
        "setup_type": "PULLBACK_CONTINUATION_GUARDED", "strategy": STRATEGY_ID,
        "diagnostics": {
            "trend_aligned": trend_aligned, "support_zone": support_zone,
            "touched_support": touched_support, "bullish_resume": bullish_resume,
            "rsi_ok": rsi_ok, "volume_ok": volume_ok,
            "floor_intact": floor_intact, "structure_intact": structure_intact,
            "volatility_controlled": volatility_controlled, "guarded_ok": guarded_ok,
        },
    }
