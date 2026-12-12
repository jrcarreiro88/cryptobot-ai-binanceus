"""Read-only live signal engine matching the user's BTC Pine Script rules.

Signals use completed Binance.US 1-hour candles. This module contains no order
submission code and cannot place real or simulated exchange orders.
"""
from __future__ import annotations

import math
from typing import Any

ONE_HOUR_MS = 60 * 60 * 1000


def ema_array(values: list[float], period: int) -> list[float]:
    """EMA with adjust=False recursion and full-period warm-up."""
    if period < 1:
        raise ValueError("EMA period must be at least 1")
    if not values:
        return []
    alpha = 2.0 / (period + 1.0)
    current = float(values[0])
    output = [math.nan] * len(values)
    for index, value in enumerate(values):
        if index:
            current = alpha * float(value) + (1.0 - alpha) * current
        if index >= period - 1:
            output[index] = current
    return output


def rma_array(values: list[float], period: int) -> list[float]:
    """Wilder RMA seeded by an SMA."""
    output = [math.nan] * len(values)
    if period < 1:
        raise ValueError("RMA period must be at least 1")
    if len(values) <= period:
        return output
    seed = values[1:period + 1]
    if not all(math.isfinite(value) for value in seed):
        return output
    output[period] = sum(seed) / period
    for index in range(period + 1, len(values)):
        output[index] = (output[index - 1] * (period - 1) + values[index]) / period
    return output


def rsi_wilder(close: list[float], period: int) -> list[float]:
    """Wilder RSI on candle closes."""
    delta = [math.nan] + [close[i] - close[i - 1] for i in range(1, len(close))]
    gains = [math.nan if not math.isfinite(v) else max(v, 0.0) for v in delta]
    losses = [math.nan if not math.isfinite(v) else max(-v, 0.0) for v in delta]
    avg_gain = rma_array(gains, period)
    avg_loss = rma_array(losses, period)
    result = [math.nan] * len(close)
    for index, (gain, loss) in enumerate(zip(avg_gain, avg_loss)):
        if not math.isfinite(gain) or not math.isfinite(loss):
            continue
        result[index] = 50.0 if gain == 0.0 and loss == 0.0 else (
            100.0 if loss == 0.0 else 100.0 - 100.0 / (1.0 + gain / loss)
        )
    return result


def sma_array(values: list[float], period: int) -> list[float]:
    """SMA with a complete lookback window."""
    if period < 1:
        raise ValueError("SMA period must be at least 1")
    output = [math.nan] * len(values)
    running = 0.0
    for index, value in enumerate(values):
        running += float(value)
        if index >= period:
            running -= float(values[index - period])
        if index >= period - 1:
            output[index] = running / period
    return output


def analyze(
    candles: list[list[Any]],
    *,
    fast_ema: int = 9,
    slow_ema: int = 21,
    trend_ema: int = 200,
    rsi_period: int = 14,
    volume_window: int = 20,
    volume_multiplier: float = 1.2,
) -> dict[str, Any]:
    """Evaluate the latest closed 1h candle using the Pine BUY/SELL conditions.

    Candle format: [open_time_ms, open, high, low, close, volume].
    SELL means close an existing spot long; it never opens a short position.
    """
    if fast_ema >= slow_ema:
        raise ValueError("fast_ema must be smaller than slow_ema")
    if min(fast_ema, slow_ema, trend_ema, rsi_period, volume_window) < 2:
        raise ValueError("Indicator periods must be at least 2")
    if volume_multiplier <= 0:
        raise ValueError("volume_multiplier must be positive")

    params = {
        "fast_ema": fast_ema, "slow_ema": slow_ema, "trend_ema": trend_ema,
        "rsi_period": rsi_period, "volume_window": volume_window,
        "volume_multiplier": float(volume_multiplier),
    }
    minimum = max(slow_ema + 1, trend_ema + 1, rsi_period + 2, volume_window + 1)
    if len(candles) < minimum:
        return {
            "strategy": "BTC_TREND_VOLUME_CLEAN_SIGNALS", "interval": "1h",
            "ready": False, "signal": "HOLD",
            "reason": f"Aguardando histórico: {len(candles)}/{minimum} candles horários fechados.",
            "candles_available": len(candles), "candles_required": minimum,
            "parameters": params,
        }

    open_times: list[int] = []
    close: list[float] = []
    volume: list[float] = []
    for row in candles:
        if len(row) < 6:
            raise ValueError("Each candle must contain open_time, OHLC and volume")
        open_times.append(int(row[0]))
        c, v = float(row[4]), float(row[5])
        if not math.isfinite(c) or c <= 0 or not math.isfinite(v) or v < 0:
            raise ValueError("Invalid candle close or volume")
        close.append(c)
        volume.append(v)
    if any(open_times[i] >= open_times[i + 1] for i in range(len(open_times) - 1)):
        raise ValueError("Candles must be strictly chronological with no duplicate open times")

    fast = ema_array(close, fast_ema)
    slow = ema_array(close, slow_ema)
    trend = ema_array(close, trend_ema)
    rsi = rsi_wilder(close, rsi_period)
    volume_average = sma_array(volume, volume_window)
    index, previous = len(close) - 1, len(close) - 2
    series = (fast, slow, trend, rsi, volume_average)
    if not all(math.isfinite(values[index]) and math.isfinite(values[previous]) for values in series):
        return {
            "strategy": "BTC_TREND_VOLUME_CLEAN_SIGNALS", "interval": "1h",
            "ready": False, "signal": "HOLD", "reason": "Indicadores ainda estão no aquecimento.",
            "bar_open_time_ms": open_times[-1], "parameters": params,
        }

    cross_up = fast[previous] <= slow[previous] and fast[index] > slow[index]
    cross_down = fast[previous] >= slow[previous] and fast[index] < slow[index]
    uptrend, downtrend = close[index] > trend[index], close[index] < trend[index]
    high_volume = volume[index] > volume_average[index] * volume_multiplier
    buy = cross_up and uptrend and 50.0 < rsi[index] < 70.0 and high_volume
    sell = cross_down and downtrend and 30.0 < rsi[index] < 50.0 and high_volume

    if buy:
        signal = "BUY"
        reason = "Cruzamento EMA de alta + filtro EMA200 + RSI 50–70 + volume confirmado."
    elif sell:
        signal = "SELL"
        reason = "Cruzamento EMA de baixa + filtro EMA200 + RSI 30–50 + volume confirmado."
    else:
        signal = "HOLD"
        checks = []
        if not (cross_up or cross_down): checks.append("sem cruzamento EMA 9/21")
        if not (uptrend or downtrend): checks.append("sem direção confirmada pela EMA200")
        if not 30.0 < rsi[index] < 70.0: checks.append("RSI fora das faixas")
        if not high_volume: checks.append("volume abaixo do filtro")
        reason = "Sem sinal completo: " + ", ".join(checks) + "." if checks else "Condições não coincidem."

    return {
        "strategy": "BTC_TREND_VOLUME_CLEAN_SIGNALS", "interval": "1h",
        "ready": True, "signal": signal, "reason": reason,
        "bar_open_time_ms": open_times[index],
        "bar_close_time_ms": open_times[index] + ONE_HOUR_MS - 1,
        "close": close[index], "ema_fast": fast[index], "ema_slow": slow[index],
        "ema_trend": trend[index], "rsi": rsi[index], "volume": volume[index],
        "volume_average": volume_average[index],
        "volume_ratio": volume[index] / volume_average[index] if volume_average[index] > 0 else None,
        "cross_up": cross_up, "cross_down": cross_down,
        "uptrend": uptrend, "downtrend": downtrend, "high_volume": high_volume,
        "buy_signal": buy, "sell_signal": sell, "parameters": params,
        "execution_policy": "Read-only analysis; no Binance.US orders are submitted by this module.",
    }
