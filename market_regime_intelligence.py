"""Deterministic market-regime classifier for closed BTC Spot candles.

Research-only: classifies conditions and permissions; never creates orders.
"""
from __future__ import annotations

from math import isfinite
from typing import Any, Dict, List


def _valid(rows: List[Dict[str, Any]]) -> bool:
    if not isinstance(rows, list) or len(rows) < 30:
        return False
    previous_ts = None
    for row in rows:
        if not isinstance(row, dict):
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


def classify_market_regime(
    candles: List[Dict[str, Any]],
    *,
    volatility_window: int = 14,
    high_volatility_multiple: float = 2.0,
    trend_efficiency_threshold: float = 0.35,
) -> Dict[str, Any]:
    """Classify TREND_UP, TREND_DOWN, RANGE, HIGH_VOLATILITY or UNKNOWN."""
    unknown = {
        "regime": "UNKNOWN",
        "confidence": None,
        "evidence": [],
        "allow_buy_research": False,
        "allow_sell_research": False,
        "execution_allowed": False,
    }
    if not _valid(candles):
        return unknown
    if (isinstance(volatility_window, bool) or not isinstance(volatility_window, int)
            or volatility_window < 5 or volatility_window >= len(candles)
            or isinstance(high_volatility_multiple, bool)
            or not isinstance(high_volatility_multiple, (int, float))
            or not isfinite(high_volatility_multiple) or high_volatility_multiple <= 1
            or isinstance(trend_efficiency_threshold, bool)
            or not isinstance(trend_efficiency_threshold, (int, float))
            or not isfinite(trend_efficiency_threshold)
            or not 0 < trend_efficiency_threshold < 1):
        return {**unknown, "reason": "invalid_configuration"}

    closes = [float(x["close"]) for x in candles]
    ranges = [
        max(float(x["high"]) - float(x["low"]),
            abs(float(x["high"]) - float(candles[i-1]["close"])),
            abs(float(x["low"]) - float(candles[i-1]["close"])))
        for i, x in enumerate(candles) if i > 0
    ]
    recent_atr = sum(ranges[-volatility_window:]) / volatility_window
    baseline = ranges[-2*volatility_window:-volatility_window]
    baseline_atr = sum(baseline) / len(baseline) if baseline else 0.0
    if baseline_atr <= 0:
        return {**unknown, "reason": "insufficient_volatility_baseline"}

    window = closes[-(volatility_window+1):]
    net_move = window[-1] - window[0]
    path = sum(abs(window[i] - window[i-1]) for i in range(1, len(window)))
    efficiency = abs(net_move) / path if path > 0 else 0.0
    high_volatility = recent_atr > baseline_atr * high_volatility_multiple
    evidence = [
        "atr_expansion" if high_volatility else "volatility_not_expanded",
        "directional_efficiency_high" if efficiency >= trend_efficiency_threshold else "directional_efficiency_low",
    ]

    if high_volatility:
        regime = "HIGH_VOLATILITY"
        confidence = min(0.99, recent_atr / (baseline_atr * high_volatility_multiple))
        allow_buy = allow_sell = False
    elif efficiency >= trend_efficiency_threshold and net_move > 0:
        regime, confidence = "TREND_UP", min(0.95, efficiency)
        allow_buy, allow_sell = True, False
    elif efficiency >= trend_efficiency_threshold and net_move < 0:
        regime, confidence = "TREND_DOWN", min(0.95, efficiency)
        allow_buy, allow_sell = False, True
    else:
        regime, confidence = "RANGE", max(0.05, 1.0-efficiency)
        allow_buy = allow_sell = False

    return {
        "regime": regime,
        "confidence": round(confidence, 4),
        "evidence": evidence,
        "net_move": net_move,
        "directional_efficiency": round(efficiency, 4),
        "recent_atr": recent_atr,
        "baseline_atr": baseline_atr,
        "allow_buy_research": allow_buy,
        "allow_sell_research": allow_sell,
        "execution_allowed": False,
    }
