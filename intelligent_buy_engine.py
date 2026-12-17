"""Deterministic, side-effect-free BUY signal research engine.

Input candles must be CLOSED OHLCV bars in chronological order. This module never
places orders and deliberately returns execution_allowed=False for every signal.
"""
from __future__ import annotations

from math import isfinite
from typing import Any, Dict, List, Optional


def _valid_candles(candles: List[Dict[str, Any]]) -> bool:
    if not isinstance(candles, list) or len(candles) < 12:
        return False
    required = ("open", "high", "low", "close", "volume")
    previous_ts = None
    for row in candles:
        if not isinstance(row, dict):
            return False
        if any(isinstance(row.get(key), bool) for key in required):
            return False
        try:
            values = [float(row[key]) for key in required]
        except (KeyError, TypeError, ValueError):
            return False
        if not all(isfinite(v) for v in values):
            return False
        o, h, lo, c, v = values
        if lo <= 0 or h < max(o, c, lo) or lo > min(o, c) or v < 0:
            return False
        # Every bar must carry a strictly increasing Unix-ms timestamp.
        # Missing timestamps can hide gaps or permit unordered candles.
        ts = row.get("timestamp")
        if isinstance(ts, bool) or not isinstance(ts, int) or ts < 0:
            return False
        if previous_ts is not None and ts <= previous_ts:
            return False
        previous_ts = ts
    return True


def _confirmed_swings(candles: List[Dict[str, Any]], left: int = 2,
                      right: int = 2) -> tuple[Optional[float], Optional[float]]:
    """Return most recent confirmed swing high/low; unconfirmed right edge is ignored."""
    last_confirmable = len(candles) - right - 1
    highs: List[float] = []
    lows: List[float] = []
    for i in range(left, last_confirmable + 1):
        window = candles[i-left:i+right+1]
        high = float(candles[i]["high"])
        low = float(candles[i]["low"])
        if high == max(float(x["high"]) for x in window):
            highs.append(high)
        if low == min(float(x["low"]) for x in window):
            lows.append(low)
    return (highs[-1] if highs else None, lows[-1] if lows else None)



def _sequential_breakout_retest(candles: List[Dict[str, Any]]) -> tuple[Optional[float], bool]:
    """Require distinct closed bars: confirmed pivot, breakout, later retest, then confirmation.

    Scan each candidate pivot's post-pivot candles once. Multiple breakouts
    before the same first retest share that retest, exactly as in the
    chronological breakout/retest definition, avoiding a nested rescan for
    every breakout attempt.
    """
    left = right = 2
    last_pivot = len(candles) - right - 2  # leave room for breakout, retest and final confirmation
    candidates: List[tuple[int, float]] = []
    for i in range(left, last_pivot + 1):
        window = candles[i-left:i+right+1]
        high = float(candles[i]["high"])
        if high == max(float(x["high"]) for x in window):
            candidates.append((i, high))

    final = candles[-1]
    final_open = float(final["open"])
    final_close = float(final["close"])
    if final_close <= final_open:
        return None, False

    # Most recent resistance that was subsequently broken and retested.
    # A single pass per pivot is sufficient: every breakout since the last
    # invalidating close shares the first qualifying retest. Once that retest
    # is evaluated, later breakouts start a new attempt.
    for pivot_index, level in reversed(candidates):
        if final_close <= level:
            continue
        active_breakout = False
        for index in range(pivot_index + right + 1, len(candles) - 1):
            close = float(candles[index]["close"])
            if close < level:
                active_breakout = False
            elif active_breakout and float(candles[index]["low"]) <= level * 1.003:
                if final_close > close:
                    return level, True
                active_breakout = False

            # Breakout bars end at len(candles)-3; the penultimate candle
            # can only be a retest, never a newly eligible breakout.
            if index <= len(candles) - 3 and close > level:
                active_breakout = True
    return None, False

def evaluate_buy_intelligence(
    candles: List[Dict[str, Any]],
    *,
    fee_rate_per_side: float = 0.0002,
    slippage_rate_per_side: float = 0.0005,
    volume_multiple: float = 1.2,
    min_net_reward_risk: float = 1.5,
) -> Dict[str, Any]:
    """Evaluate a closed-candle series and return BUY or HOLD with auditable evidence."""
    hold = {
        "action": "HOLD",
        "reason": "insufficient_or_invalid_closed_candles",
        "evidence": [],
        "entry": None,
        "stop": None,
        "target": None,
        "gross_reward_risk": None,
        "estimated_round_trip_cost_rate": None,
        "net_reward_risk": None,
        "execution_allowed": False,
        "probability": None,
    }
    if not _valid_candles(candles):
        return hold

    config = (fee_rate_per_side, slippage_rate_per_side, volume_multiple, min_net_reward_risk)
    if (any(isinstance(value, bool) or not isinstance(value, (int, float))
            or not isfinite(value) for value in config)
            or fee_rate_per_side < 0 or fee_rate_per_side >= 1
            or slippage_rate_per_side < 0 or slippage_rate_per_side >= 1
            or volume_multiple <= 0 or min_net_reward_risk <= 0):
        return {**hold, "reason": "invalid_configuration"}

    rows = candles
    current, previous = rows[-1], rows[-2]
    o, h, lo, close = (float(current[k]) for k in ("open", "high", "low", "close"))
    po, pc = float(previous["open"]), float(previous["close"])
    swing_high, swing_low = _confirmed_swings(rows)
    evidence: List[str] = []

    bullish_candle = close > o
    bullish_engulfing = (
        pc < po and close > o and o <= pc and close >= po
    )
    if bullish_engulfing:
        evidence.append("bullish_engulfing")

    volume_history = [float(x["volume"]) for x in rows[-21:-1]]
    volume_avg = sum(volume_history) / len(volume_history) if volume_history else 0.0
    volume_confirmed = volume_avg > 0 and float(current["volume"]) >= volume_avg * volume_multiple
    if volume_confirmed:
        evidence.append("volume_expansion")

    breakout = swing_high is not None and close > swing_high
    sequential_level, sequential_retest = _sequential_breakout_retest(rows)
    if breakout:
        evidence.append("close_above_confirmed_swing_high")
    if sequential_retest:
        evidence.extend([
            "breakout_confirmed_before_retest",
            "retest_held_level",
            "post_retest_confirmation",
        ])

    reversal_from_swing = (
        swing_low is not None
        and lo <= swing_low * 1.003
        and close > swing_low
        and bullish_engulfing
    )
    if reversal_from_swing:
        evidence.append("bullish_reversal_at_confirmed_swing_low")

    # A trade idea requires either a confirmed breakout/retest with volume,
    # or a swing-low engulfing reversal with volume. Otherwise remain HOLD.
    setup = (sequential_retest and volume_confirmed) or (reversal_from_swing and volume_confirmed)
    if not setup:
        return {
            **hold,
            "reason": "no_confirmed_buy_setup",
            "evidence": evidence,
            "swing_high": swing_high,
            "swing_low": swing_low,
        }

    # Do not chase a breakout after price has already moved materially
    # away from the reclaimed level. Use recent true range (ATR) so the
    # extension limit scales with the instrument's current volatility.
    if sequential_retest and sequential_level is not None:
        recent = rows[-15:]
        true_ranges = []
        previous_close = float(recent[0]["close"])
        for candle in recent[1:]:
            candle_high = float(candle["high"])
            candle_low = float(candle["low"])
            true_ranges.append(max(
                candle_high - candle_low,
                abs(candle_high - previous_close),
                abs(candle_low - previous_close),
            ))
            previous_close = float(candle["close"])
        atr = sum(true_ranges) / len(true_ranges) if true_ranges else 0.0
        max_extension = max(1.5 * atr, sequential_level * 0.003)
        if close - sequential_level > max_extension:
            return {
                **hold,
                "reason": "entry_too_extended_from_breakout",
                "evidence": evidence + ["breakout_entry_exceeds_atr_extension_limit"],
                "entry": close,
                "swing_high": swing_high,
                "swing_low": swing_low,
                "breakout_level": sequential_level,
                "breakout_extension": close - sequential_level,
                "max_allowed_extension": max_extension,
            }

    entry = close
    recent_lows = [float(x["low"]) for x in rows[-6:-1]]
    stop = min(recent_lows) if recent_lows else lo
    if stop >= entry:
        return {**hold, "reason": "invalid_stop_geometry", "evidence": evidence}
    risk = entry - stop
    target = entry + 2.0 * risk
    gross_rr = (target - entry) / risk
    cost_rate = 2.0 * (fee_rate_per_side + slippage_rate_per_side)
    estimated_cost = entry * cost_rate
    net_reward = (target - entry) - estimated_cost
    net_risk = (entry - stop) + estimated_cost
    net_rr = net_reward / net_risk if net_risk > 0 else 0.0
    if net_rr < min_net_reward_risk:
        return {
            **hold,
            "reason": "net_reward_risk_below_threshold",
            "evidence": evidence,
            "entry": entry,
            "stop": stop,
            "target": target,
            "gross_reward_risk": gross_rr,
            "estimated_round_trip_cost_rate": cost_rate,
            "net_reward_risk": net_rr,
            "swing_high": swing_high,
            "swing_low": swing_low,
        }

    return {
        "action": "BUY",
        "reason": "confirmed_structure_setup_research_only",
        "evidence": evidence,
        "entry": entry,
        "stop": stop,
        "target": target,
        "gross_reward_risk": gross_rr,
        "estimated_round_trip_cost_rate": cost_rate,
        "net_reward_risk": net_rr,
        "execution_allowed": False,
        "probability": None,
        "swing_high": swing_high,
        "swing_low": swing_low,
    }
