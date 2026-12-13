"""Conservative daily BTC/USD trend/momentum candidate (research only)."""
from __future__ import annotations

from math import sqrt
from typing import Any

LOOKBACK_MOMENTUM = 28
TREND_PERIOD = 100
EXIT_TREND_PERIOD = 50
ATR_PERIOD = 20
ATR_MULTIPLE = 3.0


def sma(values: list[float], period: int) -> float | None:
    if len(values) < period:
        return None
    return sum(values[-period:]) / period


def atr(candles: list[list[Any]], period: int = ATR_PERIOD) -> float | None:
    if len(candles) < period + 1:
        return None
    trs = []
    for i in range(1, len(candles)):
        high, low, prev_close = float(candles[i][2]), float(candles[i][3]), float(candles[i - 1][4])
        trs.append(max(high - low, abs(high - prev_close), abs(low - prev_close)))
    if len(trs) < period:
        return None
    value = sum(trs[:period]) / period
    for item in trs[period:]:
        value = ((period - 1) * value + item) / period
    return value


def signal(candles: list[list[Any]]) -> dict[str, Any]:
    """Evaluate only completed daily candles; caller executes at next day's open."""
    closes = [float(c[4]) for c in candles]
    trend = sma(closes, TREND_PERIOD)
    exit_trend = sma(closes, EXIT_TREND_PERIOD)
    volatility = atr(candles)
    if trend is None or exit_trend is None or volatility is None or len(closes) <= LOOKBACK_MOMENTUM:
        return {"action": "HOLD", "reason": "insufficient_history"}
    momentum = closes[-1] / closes[-1 - LOOKBACK_MOMENTUM] - 1.0
    entry = closes[-1] > trend and momentum > 0
    exit_signal = closes[-1] < exit_trend or momentum <= 0
    return {
        "action": "BUY" if entry else ("EXIT" if exit_signal else "HOLD"),
        "close": closes[-1],
        "sma100": trend,
        "sma50": exit_trend,
        "momentum_28d": momentum,
        "atr20": volatility,
        "initial_stop_distance": ATR_MULTIPLE * volatility,
        "reason": "28d_positive_momentum_above_100d_SMA" if entry else (
            "close_below_50d_SMA_or_nonpositive_momentum" if exit_signal else "no_edge"
        ),
    }


def size_position(price: float, atr20: float, max_order_usd: float = 15.0,
                  max_risk_usd: float = 0.50, max_exposure_usd: float = 20.0) -> float:
    if price <= 0 or atr20 <= 0:
        return 0.0
    risk_fraction = ATR_MULTIPLE * atr20 / price
    if risk_fraction <= 0:
        return 0.0
    return min(max_order_usd, max_exposure_usd, max_risk_usd / risk_fraction)
