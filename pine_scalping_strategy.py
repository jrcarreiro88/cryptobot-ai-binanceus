"""Read-only Python mirror of the user's BTC 1m Binance.US Spot Pine strategy.

The strategy is LONG-only: EMA 9/21 bullish crossover, RSI 50-70 and volume
above SMA20 * 1.2. It uses a 0.5 ATR initial stop, 1.0 ATR target and a
trailing stop configured to activate after 50% of the target with a 0.25 ATR
offset. This module only creates SHADOW signals; it never submits orders.
"""
from __future__ import annotations

from typing import Any

EMA_FAST_LEN = 9
EMA_SLOW_LEN = 21
RSI_LEN = 14
VOLUME_WINDOW = 20
VOLUME_MULTIPLIER = 1.2
ATR_LEN = 14
STOP_ATR_MULTIPLIER = 0.5
TARGET_ATR_MULTIPLIER = 1.0
TRAIL_ACTIVATION_TARGET_FRACTION = 0.5
TRAIL_DISTANCE_ATR_MULTIPLIER = 0.25
PINE_BACKTEST_COMMISSION_PERCENT = 0.075
PINE_INITIAL_CAPITAL = 1000.0
PINE_POSITION_PERCENT = 95.0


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
    """Wilder's RMA, seeded with an SMA of the first period valid values."""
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
    highs = [float(row[2]) for row in candles]
    lows = [float(row[3]) for row in candles]
    closes = [float(row[4]) for row in candles]
    volumes = [float(row[5]) for row in candles]

    gains: list[float | None] = [None]
    losses: list[float | None] = [None]
    true_range: list[float | None] = [highs[0] - lows[0]]
    for index in range(1, len(candles)):
        change = closes[index] - closes[index - 1]
        gains.append(max(change, 0.0))
        losses.append(max(-change, 0.0))
        true_range.append(max(
            highs[index] - lows[index],
            abs(highs[index] - closes[index - 1]),
            abs(lows[index] - closes[index - 1]),
        ))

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

    return {
        "high": [float(value) for value in highs],
        "low": [float(value) for value in lows],
        "close": [float(value) for value in closes],
        "volume": [float(value) for value in volumes],
        "ema_fast": _ema(closes, EMA_FAST_LEN),
        "ema_slow": _ema(closes, EMA_SLOW_LEN),
        "rsi": rsi,
        "volume_average": _sma(volumes, VOLUME_WINDOW),
        "atr": _rma(true_range, ATR_LEN),
    }


def analyze(candles: list[list[Any]]) -> dict[str, Any]:
    """Evaluate the latest completed 1m candle using the supplied Spot LONG rules."""
    strategy_name = "BTC_1M_SPOT_EMA_RSI_VOLUME_TRAILING"
    if len(candles) < VOLUME_WINDOW:
        return {
            "ready": False,
            "signal": "HOLD",
            "buy_signal": False,
            "short_signal": False,
            "reason": f"Aguardando histórico de 1m: {len(candles)}/{VOLUME_WINDOW} candles fechados.",
            "interval": "1m",
            "execution_mode": "SHADOW_ONLY",
            "strategy": strategy_name,
            "long_only": True,
            "spot_short_supported": False,
        }

    ind = _indicators(candles)
    index = len(candles) - 1
    previous = index - 1
    needed = ("ema_fast", "ema_slow", "rsi", "volume_average", "atr")
    if any(ind[key][index] is None for key in needed):
        return {
            "ready": False,
            "signal": "HOLD",
            "buy_signal": False,
            "short_signal": False,
            "reason": "Indicadores ainda não possuem histórico suficiente.",
            "interval": "1m",
            "execution_mode": "SHADOW_ONLY",
            "strategy": strategy_name,
            "long_only": True,
            "spot_short_supported": False,
        }

    fast = float(ind["ema_fast"][index])
    slow = float(ind["ema_slow"][index])
    previous_fast = float(ind["ema_fast"][previous])
    previous_slow = float(ind["ema_slow"][previous])
    rsi = float(ind["rsi"][index])
    volume = float(ind["volume"][index])
    volume_average = float(ind["volume_average"][index])
    atr = float(ind["atr"][index])
    close = float(ind["close"][index])

    bullish_cross = fast > slow and previous_fast <= previous_slow
    rsi_ok = 50.0 < rsi < 70.0
    volume_ok = volume > volume_average * VOLUME_MULTIPLIER
    buy_signal = bullish_cross and rsi_ok and volume_ok

    plan = None
    if buy_signal:
        initial_stop = close - atr * STOP_ATR_MULTIPLIER
        take_profit = close + atr * TARGET_ATR_MULTIPLIER
        trail_activation_distance = atr * TARGET_ATR_MULTIPLIER * TRAIL_ACTIVATION_TARGET_FRACTION
        trail_activation_price = close + trail_activation_distance
        trail_distance = atr * TRAIL_DISTANCE_ATR_MULTIPLIER
        plan = {
            "direction": "LONG",
            "reference_entry": close,
            "initial_stop": initial_stop,
            "take_profit": take_profit,
            "trail_activation_price": trail_activation_price,
            "trail_activation_distance": trail_activation_distance,
            "trail_distance": trail_distance,
            "reward_risk": TARGET_ATR_MULTIPLIER / STOP_ATR_MULTIPLIER,
            "atr": atr,
        }
        signal = "BUY"
        reason = (
            "BUY confirmado: cruzamento altista EMA 9/21, RSI entre 50 e 70 "
            "e volume acima de SMA20 x 1,2. SL 0,5 ATR, TP 1,0 ATR e trailing "
            "configurado para ativar a 50% do alvo com distância de 0,25 ATR. "
            "Modo SHADOW; nenhuma ordem enviada."
        )
    else:
        missing = []
        if not bullish_cross:
            missing.append("sem cruzamento altista EMA 9/21")
        if not rsi_ok:
            missing.append("RSI fora do intervalo 50-70")
        if not volume_ok:
            missing.append("volume não superou SMA20 x 1,2")
        signal = "HOLD"
        reason = "Sem entrada: " + "; ".join(missing) + "."

    return {
        "ready": True,
        "strategy": strategy_name,
        "interval": "1m",
        "signal": signal,
        "buy_signal": buy_signal,
        "short_signal": False,
        "reason": reason,
        "bar_open_time_ms": int(candles[index][0]),
        "close": close,
        "ema_fast": fast,
        "ema_slow": slow,
        "rsi": rsi,
        "volume": volume,
        "volume_average": volume_average,
        "volume_ratio": volume / volume_average if volume_average > 0 else None,
        "atr": atr,
        "bullish_cross": bullish_cross,
        "rsi_ok": rsi_ok,
        "volume_ok": volume_ok,
        "plan": plan,
        "parameters": {
            "ema_fast": EMA_FAST_LEN,
            "ema_slow": EMA_SLOW_LEN,
            "rsi_period": RSI_LEN,
            "volume_window": VOLUME_WINDOW,
            "volume_multiplier": VOLUME_MULTIPLIER,
            "atr_period": ATR_LEN,
            "stop_atr_multiplier": STOP_ATR_MULTIPLIER,
            "target_atr_multiplier": TARGET_ATR_MULTIPLIER,
            "trail_activation_target_fraction": TRAIL_ACTIVATION_TARGET_FRACTION,
            "trail_distance_atr_multiplier": TRAIL_DISTANCE_ATR_MULTIPLIER,
            "initial_capital": PINE_INITIAL_CAPITAL,
            "position_percent": PINE_POSITION_PERCENT,
            "commission_percent_per_side": PINE_BACKTEST_COMMISSION_PERCENT,
            "trailing_stop": True,
            "trailing_parameters_recomputed_each_bar": True,
        },
        "execution_mode": "SHADOW_ONLY",
        "long_only": True,
        "spot_short_supported": False,
        "webhook_placeholders_used": False,
    }
