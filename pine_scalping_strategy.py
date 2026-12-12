"""Read-only Pine-style 1-minute BTC scalping signal engine.

This module mirrors the supplied TradingView entry filters and ATR/trailing
levels for research. It never sends exchange orders. SELL signals represent
short entries in the Pine strategy and are unsupported by a spot-only account.
"""
from __future__ import annotations

from typing import Any

EMA_FAST_LEN = 9
EMA_SLOW_LEN = 21
EMA_TREND_LEN = 100
RSI_LEN = 14
VOLUME_WINDOW = 20
VOLUME_MULTIPLIER = 1.3
ADX_THRESHOLD = 20.0
ATR_LEN = 14
STOP_ATR_MULTIPLIER = 1.8
TARGET_ATR_MULTIPLIER = 1.2
TRAIL_TRIGGER = 0.5


def _ema(values: list[float], period: int) -> list[float | None]:
    alpha = 2.0 / (period + 1.0)
    out: list[float | None] = []
    previous: float | None = None
    for value in values:
        previous = value if previous is None else alpha * value + (1.0 - alpha) * previous
        out.append(previous)
    return out


def _sma(values: list[float], period: int) -> list[float | None]:
    out: list[float | None] = []
    window: list[float] = []
    total = 0.0
    for value in values:
        window.append(value)
        total += value
        if len(window) > period:
            total -= window.pop(0)
        out.append(total / period if len(window) == period else None)
    return out


def _rma(values: list[float | None], period: int) -> list[float | None]:
    """Wilder's RMA, seeded with the SMA of the first period valid values."""
    out: list[float | None] = [None] * len(values)
    seed: list[float] = []
    previous: float | None = None
    for index, value in enumerate(values):
        if value is None:
            continue
        if previous is None:
            seed.append(value)
            if len(seed) == period:
                previous = sum(seed) / period
                out[index] = previous
        else:
            previous = ((period - 1) * previous + value) / period
            out[index] = previous
    return out


def _indicators(candles: list[list[Any]]) -> dict[str, list[float | None]]:
    opens = [float(row[1]) for row in candles]
    highs = [float(row[2]) for row in candles]
    lows = [float(row[3]) for row in candles]
    closes = [float(row[4]) for row in candles]
    volumes = [float(row[5]) for row in candles]

    ema_fast = _ema(closes, EMA_FAST_LEN)
    ema_slow = _ema(closes, EMA_SLOW_LEN)
    ema_trend = _ema(closes, EMA_TREND_LEN)
    volume_average = _sma(volumes, VOLUME_WINDOW)

    gains: list[float | None] = [None]
    losses: list[float | None] = [None]
    true_range: list[float | None] = [highs[0] - lows[0]]
    plus_dm: list[float | None] = [None]
    minus_dm: list[float | None] = [None]
    for index in range(1, len(candles)):
        change = closes[index] - closes[index - 1]
        gains.append(max(change, 0.0))
        losses.append(max(-change, 0.0))
        true_range.append(max(
            highs[index] - lows[index],
            abs(highs[index] - closes[index - 1]),
            abs(lows[index] - closes[index - 1]),
        ))
        upward = highs[index] - highs[index - 1]
        downward = lows[index - 1] - lows[index]
        plus_dm.append(upward if upward > downward and upward > 0 else 0.0)
        minus_dm.append(downward if downward > upward and downward > 0 else 0.0)

    average_gain = _rma(gains, RSI_LEN)
    average_loss = _rma(losses, RSI_LEN)
    rsi: list[float | None] = []
    for gain, loss in zip(average_gain, average_loss):
        if gain is None or loss is None:
            rsi.append(None)
        elif loss == 0:
            rsi.append(100.0)
        else:
            rsi.append(100.0 - 100.0 / (1.0 + gain / loss))

    atr = _rma(true_range, ATR_LEN)
    dmi_atr = _rma(true_range, 14)
    plus_smoothed = _rma(plus_dm, 14)
    minus_smoothed = _rma(minus_dm, 14)
    dx: list[float | None] = []
    for current_atr, plus, minus in zip(dmi_atr, plus_smoothed, minus_smoothed):
        if current_atr is None or current_atr == 0 or plus is None or minus is None:
            dx.append(None)
            continue
        plus_di = 100.0 * plus / current_atr
        minus_di = 100.0 * minus / current_atr
        denominator = plus_di + minus_di
        dx.append(0.0 if denominator == 0 else 100.0 * abs(plus_di - minus_di) / denominator)
    adx = _rma(dx, 14)

    return {
        "open": [float(x) for x in opens],
        "high": [float(x) for x in highs],
        "low": [float(x) for x in lows],
        "close": [float(x) for x in closes],
        "volume": [float(x) for x in volumes],
        "ema_fast": ema_fast,
        "ema_slow": ema_slow,
        "ema_trend": ema_trend,
        "rsi": rsi,
        "volume_average": volume_average,
        "atr": atr,
        "adx": adx,
    }


def analyze(candles: list[list[Any]]) -> dict[str, Any]:
    """Evaluate the latest completed 1m candle; return a signal and risk levels."""
    if len(candles) < 120:
        return {
            "ready": False,
            "signal": "HOLD",
            "reason": f"Aguardando histórico de 1m: {len(candles)}/120 candles fechados.",
            "interval": "1m",
            "execution_mode": "SHADOW_ONLY",
        }

    ind = _indicators(candles)
    i = len(candles) - 1
    previous = i - 1
    needed = ("ema_fast", "ema_slow", "ema_trend", "rsi", "volume_average", "atr", "adx")
    if any(ind[key][i] is None for key in needed):
        return {
            "ready": False,
            "signal": "HOLD",
            "reason": "Indicadores ainda não possuem histórico suficiente.",
            "interval": "1m",
            "execution_mode": "SHADOW_ONLY",
        }

    fast = float(ind["ema_fast"][i])
    slow = float(ind["ema_slow"][i])
    trend = float(ind["ema_trend"][i])
    rsi = float(ind["rsi"][i])
    volume = float(ind["volume"][i])
    volume_average = float(ind["volume_average"][i])
    atr = float(ind["atr"][i])
    adx = float(ind["adx"][i])
    close = float(ind["close"][i])
    high = float(ind["high"][i])
    low = float(ind["low"][i])

    previous_fast = float(ind["ema_fast"][previous])
    previous_slow = float(ind["ema_slow"][previous])
    cross_up = fast > slow and previous_fast <= previous_slow
    cross_down = fast < slow and previous_fast >= previous_slow
    uptrend = close > trend and fast > trend
    downtrend = close < trend and fast < trend
    high_volume = volume > volume_average * VOLUME_MULTIPLIER
    strong_trend = adx > ADX_THRESHOLD

    buy_signal = (
        cross_up and uptrend and 52.0 < rsi < 70.0
        and high_volume and strong_trend
    )
    sell_signal = (
        cross_down and downtrend and 30.0 < rsi < 48.0
        and high_volume and strong_trend
    )

    if buy_signal:
        stop = close - atr * STOP_ATR_MULTIPLIER
        target = close + atr * TARGET_ATR_MULTIPLIER
        target_distance = target - close
        signal = "BUY"
        reason = "Cruzamento EMA 9/21 + tendência EMA100 + RSI + volume + ADX confirmados."
        plan = {
            "reference_entry": close,
            "initial_stop": stop,
            "take_profit": target,
            "trail_activation_price": close + target_distance * TRAIL_TRIGGER,
            "breakeven_plus_fees_stop": close * 1.001,
            "reward_risk": TARGET_ATR_MULTIPLIER / STOP_ATR_MULTIPLIER,
            "trailing_trigger_fraction": TRAIL_TRIGGER,
        }
    elif sell_signal:
        signal = "SELL_SHORT_UNAVAILABLE_SPOT"
        reason = (
            "Sinal SELL do Pine confirmado, mas a estratégia original abre SHORT; "
            "venda a descoberto não está disponível no executor Spot BTC/USD."
        )
        plan = None
    else:
        signal = "HOLD"
        missing = []
        if not (cross_up or cross_down):
            missing.append("sem cruzamento EMA 9/21")
        if not (uptrend or downtrend):
            missing.append("sem filtro direcional EMA100")
        if not (52.0 < rsi < 70.0 or 30.0 < rsi < 48.0):
            missing.append("RSI fora das faixas de entrada")
        if not high_volume:
            missing.append("volume abaixo de 1,3x da média")
        if not strong_trend:
            missing.append("ADX abaixo de 20")
        reason = "Sinal incompleto: " + (", ".join(missing) if missing else "condições não alinhadas") + "."
        plan = None

    return {
        "ready": True,
        "interval": "1m",
        "signal": signal,
        "buy_signal": buy_signal,
        "sell_signal": sell_signal,
        "reason": reason,
        "bar_open_time_ms": int(candles[i][0]),
        "close": close,
        "ema_fast": fast,
        "ema_slow": slow,
        "ema_trend": trend,
        "rsi": rsi,
        "volume": volume,
        "volume_average": volume_average,
        "volume_ratio": volume / volume_average if volume_average > 0 else None,
        "adx": adx,
        "atr": atr,
        "uptrend": uptrend,
        "downtrend": downtrend,
        "high_volume": high_volume,
        "strong_trend": strong_trend,
        "plan": plan,
        "parameters": {
            "ema_fast": EMA_FAST_LEN,
            "ema_slow": EMA_SLOW_LEN,
            "ema_trend": EMA_TREND_LEN,
            "rsi_period": RSI_LEN,
            "volume_window": VOLUME_WINDOW,
            "volume_multiplier": VOLUME_MULTIPLIER,
            "adx_threshold": ADX_THRESHOLD,
            "atr_period": ATR_LEN,
            "stop_atr_multiplier": STOP_ATR_MULTIPLIER,
            "target_atr_multiplier": TARGET_ATR_MULTIPLIER,
            "trailing_trigger": TRAIL_TRIGGER,
        },
        "execution_mode": "SHADOW_ONLY",
        "spot_short_supported": False,
    }


def update_long_trailing(position: dict[str, Any], candle: list[Any]) -> dict[str, Any]:
    """Purely calculate the Pine long trailing stop from a completed 1m candle."""
    updated = dict(position)
    reference = float(updated["reference_entry"])
    target = float(updated["take_profit"])
    stop = float(updated["stop"])
    highest = max(float(updated.get("highest_price", reference)), float(candle[2]))
    target_distance = target - reference
    if target_distance <= 0:
        raise ValueError("Take profit must be above the long reference entry.")
    active = bool(updated.get("trailing_active", False))
    if highest >= reference + target_distance * TRAIL_TRIGGER:
        active = True
    if active:
        candidate = max(reference * 1.001, highest - target_distance * (1.0 - TRAIL_TRIGGER))
        stop = max(stop, candidate)
    updated.update({
        "highest_price": highest,
        "stop": stop,
        "trailing_active": active,
    })
    return updated
