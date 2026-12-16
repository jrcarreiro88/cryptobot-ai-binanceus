"""Deterministic Spot SELL/HOLD research engine; never shorts or places orders."""
from __future__ import annotations

from math import isfinite
from typing import Any, Dict, List


def _valid(candles: List[Dict[str, Any]]) -> bool:
    if not isinstance(candles, list) or len(candles) < 12:
        return False
    previous_ts = None
    for row in candles:
        if not isinstance(row, dict):
            return False
        if any(isinstance(row.get(key), bool) for key in ("open", "high", "low", "close", "volume")):
            return False
        try:
            o, h, lo, c, v = (float(row[k]) for k in ("open", "high", "low", "close", "volume"))
        except (KeyError, TypeError, ValueError):
            return False
        if not all(isfinite(x) for x in (o, h, lo, c, v)):
            return False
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


def evaluate_sell_intelligence(
    candles: List[Dict[str, Any]],
    *,
    free_btc: float,
    fee_rate_per_side: float = 0.0002,
    slippage_rate_per_side: float = 0.0005,
    volume_multiple: float = 1.2,
    min_bearish_confirmations: int = 2,
) -> Dict[str, Any]:
    """Return SELL only for free BTC inventory; locked/borrowed BTC is never considered."""
    hold = {
        "action": "HOLD",
        "reason": "invalid_market_data_or_inventory",
        "evidence": [],
        "free_btc": None,
        "sellable_btc": 0.0,
        "execution_allowed": False,
        "short_allowed": False,
    }
    if isinstance(free_btc, bool) or not isinstance(free_btc, (int, float)):
        return hold
    try:
        inventory = float(free_btc)
    except (TypeError, ValueError, OverflowError):
        return hold
    if not isfinite(inventory) or inventory <= 0 or not _valid(candles):
        return hold
    numeric_config = (fee_rate_per_side, slippage_rate_per_side, volume_multiple)
    if (any(isinstance(value, bool) or not isinstance(value, (int, float))
            or not isfinite(value) for value in numeric_config)
            or fee_rate_per_side < 0 or fee_rate_per_side >= 1
            or slippage_rate_per_side < 0 or slippage_rate_per_side >= 1
            or volume_multiple <= 0
            or isinstance(min_bearish_confirmations, bool)
            or not isinstance(min_bearish_confirmations, int)
            or min_bearish_confirmations < 1):
        return {**hold, "reason": "invalid_configuration", "free_btc": inventory}

    rows = candles
    cur, prev = rows[-1], rows[-2]
    o, close = float(cur["open"]), float(cur["close"])
    po, pc = float(prev["open"]), float(prev["close"])
    bearish_engulfing = pc > po and close < o and o >= pc and close <= po
    # Confirm a swing low using only closed bars, then detect a close below it.
    swing_lows = []
    for i in range(2, len(rows) - 2):
        low = float(rows[i]["low"])
        if low == min(float(x["low"]) for x in rows[i-2:i+3]):
            swing_lows.append((i, low))
    swing_low = swing_lows[-1][1] if swing_lows else None
    structure_break = swing_low is not None and close < swing_low

    # Independent bearish evidence groups; LH/LL and three lower closes are
    # treated as one structure group, not two independent confirmations.
    last = rows[-4:]
    lower_high_lower_low = (
        float(last[-1]["high"]) < float(last[-2]["high"]) < float(last[-3]["high"])
        and float(last[-1]["low"]) < float(last[-2]["low"]) < float(last[-3]["low"])
    )
    three_lower_closes = all(
        float(rows[-i]["close"]) < float(rows[-i-1]["close"])
        for i in (1, 2, 3)
    )
    structure_pattern = lower_high_lower_low or three_lower_closes

    volume_history = [float(x["volume"]) for x in rows[-21:-1]]
    average_volume = sum(volume_history) / len(volume_history) if volume_history else 0.0
    bearish_volume = (
        close < o and average_volume > 0
        and float(cur["volume"]) >= average_volume * volume_multiple
    )

    evidence = []
    if structure_break:
        evidence.append("support_structure_break")
    if bearish_engulfing:
        evidence.append("bearish_engulfing")
    if structure_pattern:
        evidence.append("lower_high_lower_low_or_three_lower_closes")
    if bearish_volume:
        evidence.append("bearish_volume_expansion")

    independent = sum((structure_break, bearish_engulfing, structure_pattern, bearish_volume))
    if not structure_break and independent < min_bearish_confirmations:
        return {
            **hold,
            "reason": "insufficient_independent_bearish_evidence",
            "evidence": evidence,
            "free_btc": inventory,
            "sellable_btc": 0.0,
            "swing_low": swing_low,
            "independent_bearish_confirmations": independent,
        }

    return {
        "action": "SELL",
        "reason": "confirmed_bearish_spot_exit_research_only",
        "evidence": evidence,
        "free_btc": inventory,
        "sellable_btc": inventory,
        "swing_low": swing_low,
        "independent_bearish_confirmations": independent,
        "estimated_round_trip_cost_rate": 2.0 * (fee_rate_per_side + slippage_rate_per_side),
        "execution_allowed": False,
        "short_allowed": False,
    }
