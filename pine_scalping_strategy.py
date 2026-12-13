"""Read-only mirror of the selected BTC 1m Binance.US Spot Pine strategy.

Blue Line = midpoint of the highest high and lowest low across the latest
15 completed one-minute candles. This module produces signals and position
management instructions; live order execution is handled separately.
"""
from __future__ import annotations

from typing import Any

MIDLINE_LEN = 15
ATR_LEN = 14
EMA_FAST_LEN = 9
EMA_SLOW_LEN = 21
RSI_LEN = 14
VOLUME_WINDOW = 20
VOLUME_MULTIPLIER = 1.2
STOP_ATR_MULTIPLIER = 0.5
TARGET_ATR_MULTIPLIER = 1.0
BREAKEVEN_TARGET_FRACTION = 0.5
PINE_BACKTEST_COMMISSION_PERCENT = 0.02
PINE_INITIAL_CAPITAL = 20.0
PINE_POSITION_PERCENT = 95.0
USE_BREAKEVEN = True
USE_MIDLINE_EXIT = False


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
    """Wilder RMA, seeded by the first SMA of valid values."""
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




def _adx_components(
    highs: list[float],
    lows: list[float],
    closes: list[float],
    period: int = 14,
) -> tuple[list[float | None], list[float | None], list[float | None]]:
    """Standard Wilder +DI/-DI/ADX, seeded by 14-period Wilder RMAs."""
    true_range: list[float] = []
    plus_dm: list[float] = []
    minus_dm: list[float] = []
    for index in range(len(closes)):
        if index == 0:
            true_range.append(highs[index] - lows[index])
            plus_dm.append(0.0)
            minus_dm.append(0.0)
            continue
        up_move = highs[index] - highs[index - 1]
        down_move = lows[index - 1] - lows[index]
        plus_dm.append(up_move if up_move > down_move and up_move > 0.0 else 0.0)
        minus_dm.append(down_move if down_move > up_move and down_move > 0.0 else 0.0)
        true_range.append(max(
            highs[index] - lows[index],
            abs(highs[index] - closes[index - 1]),
            abs(lows[index] - closes[index - 1]),
        ))

    smoothed_tr = _rma(true_range, period)
    smoothed_plus = _rma(plus_dm, period)
    smoothed_minus = _rma(minus_dm, period)
    plus_di: list[float | None] = []
    minus_di: list[float | None] = []
    dx: list[float | None] = []
    for tr, plus, minus in zip(smoothed_tr, smoothed_plus, smoothed_minus):
        if tr is None or plus is None or minus is None:
            plus_di.append(None)
            minus_di.append(None)
            dx.append(None)
            continue
        pdi = 100.0 * plus / tr if tr > 0 else 0.0
        mdi = 100.0 * minus / tr if tr > 0 else 0.0
        denominator = pdi + mdi
        plus_di.append(pdi)
        minus_di.append(mdi)
        dx.append(100.0 * abs(pdi - mdi) / denominator if denominator > 0 else 0.0)

    adx = _rma(dx, period)
    return plus_di, minus_di, adx

def _indicators(candles: list[list[Any]]) -> dict[str, list[float | None]]:
    highs = [float(row[2]) for row in candles]
    lows = [float(row[3]) for row in candles]
    closes = [float(row[4]) for row in candles]
    volumes = [float(row[5]) for row in candles]

    true_range: list[float | None] = [highs[0] - lows[0]]
    gains: list[float | None] = [None]
    losses: list[float | None] = [None]
    for index in range(1, len(candles)):
        previous_close = closes[index - 1]
        true_range.append(max(
            highs[index] - lows[index],
            abs(highs[index] - previous_close),
            abs(lows[index] - previous_close),
        ))
        change = closes[index] - previous_close
        gains.append(max(change, 0.0))
        losses.append(max(-change, 0.0))

    avg_gain = _rma(gains, RSI_LEN)
    avg_loss = _rma(losses, RSI_LEN)
    rsi: list[float | None] = []
    for gain, loss in zip(avg_gain, avg_loss):
        if gain is None or loss is None:
            rsi.append(None)
        elif loss == 0:
            rsi.append(100.0)
        else:
            rsi.append(100.0 - 100.0 / (1.0 + gain / loss))

    mid_high: list[float | None] = []
    mid_low: list[float | None] = []
    mid_line: list[float | None] = []
    for index in range(len(candles)):
        start = max(0, index - MIDLINE_LEN + 1)
        range_high = max(highs[start:index + 1])
        range_low = min(lows[start:index + 1])
        mid_high.append(range_high)
        mid_low.append(range_low)
        mid_line.append((range_high + range_low) / 2.0)

    plus_di_14, minus_di_14, adx_14 = _adx_components(highs, lows, closes, 14)

    return {
        "high": highs,
        "low": lows,
        "close": closes,
        "volume": volumes,
        "ema_fast": _ema(closes, EMA_FAST_LEN),
        "ema_slow": _ema(closes, EMA_SLOW_LEN),
        "rsi": rsi,
        "volume_average": _sma(volumes, VOLUME_WINDOW),
        "atr": _rma(true_range, ATR_LEN),
        "mid_high": mid_high,
        "mid_low": mid_low,
        "mid_line": mid_line,
        "ema_50": _ema(closes, 50),
        "ema_200": _ema(closes, 200),
        "plus_di_14": plus_di_14,
        "minus_di_14": minus_di_14,
        "adx_14": adx_14,
    }


def analyze(
    candles: list[list[Any]],
    position: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Evaluate the latest completed 1m candle and optional open position."""
    strategy_name = "BTC_1M_SPOT_BLUE_MIDLINE_15"
    minimum = max(MIDLINE_LEN, VOLUME_WINDOW, ATR_LEN + 1, RSI_LEN + 1, EMA_SLOW_LEN + 1)
    if len(candles) < minimum:
        return {
            "ready": False, "signal": "HOLD", "buy_signal": False,
            "exit_signal": None, "reason": f"Aguardando histórico de 1m: {len(candles)}/{minimum} candles fechados.",
            "interval": "1m", "execution_mode": "SHADOW_ONLY",
            "strategy": strategy_name, "long_only": True,
        }

    ind = _indicators(candles)
    index = len(candles) - 1
    previous = index - 1
    needed = ("ema_fast", "ema_slow", "rsi", "volume_average", "atr", "mid_line")
    if any(ind[key][index] is None for key in needed):
        return {
            "ready": False, "signal": "HOLD", "buy_signal": False,
            "exit_signal": None, "reason": "Indicadores ainda não possuem histórico suficiente.",
            "interval": "1m", "execution_mode": "SHADOW_ONLY",
            "strategy": strategy_name, "long_only": True,
        }

    fast = float(ind["ema_fast"][index])
    slow = float(ind["ema_slow"][index])
    previous_fast = float(ind["ema_fast"][previous])
    previous_slow = float(ind["ema_slow"][previous])
    close = float(ind["close"][index])
    previous_close = float(ind["close"][previous])
    high = float(ind["high"][index])
    rsi = float(ind["rsi"][index])
    volume = float(ind["volume"][index])
    volume_average = float(ind["volume_average"][index])
    atr = float(ind["atr"][index])
    mid_line = float(ind["mid_line"][index])
    previous_mid_line = float(ind["mid_line"][previous])
    range_high = float(ind["mid_high"][index])
    range_low = float(ind["mid_low"][index])

    ema_cross = fast > slow and previous_fast <= previous_slow and close > mid_line
    mid_cross = close > mid_line and previous_close <= previous_mid_line and fast > slow
    rsi_ok = 50.0 < rsi < 70.0
    volume_ok = volume > volume_average * VOLUME_MULTIPLIER
    buy_signal = (ema_cross or mid_cross) and rsi_ok and volume_ok and position is None

    midline_crossunder = previous_close >= previous_mid_line and close < mid_line
    exit_signal = "SELL" if position and USE_MIDLINE_EXIT and midline_crossunder else None
    breakeven_trigger_price = None
    breakeven_triggered = False
    if position and USE_BREAKEVEN:
        breakeven_trigger_price = float(position.get("breakeven_trigger_price") or 0.0)
        breakeven_triggered = breakeven_trigger_price > 0 and high >= breakeven_trigger_price

    plan = None
    if buy_signal:
        initial_stop = close - atr * STOP_ATR_MULTIPLIER
        take_profit = close + atr * TARGET_ATR_MULTIPLIER
        breakeven_trigger_price = close + atr * TARGET_ATR_MULTIPLIER * BREAKEVEN_TARGET_FRACTION
        plan = {
            "direction": "LONG",
            "reference_entry": close,
            "initial_stop": initial_stop,
            "take_profit": take_profit,
            "breakeven_trigger_price": breakeven_trigger_price,
            "mid_line": mid_line,
            "range_high": range_high,
            "range_low": range_low,
            "risk_distance": close - initial_stop,
            "reward_distance": take_profit - close,
            "reward_risk": TARGET_ATR_MULTIPLIER / STOP_ATR_MULTIPLIER,
            "atr": atr,
        }
        signal = "BUY"
        reason = (
            "BUY confirmado: EMA 9/21 cruzou para alta ou o preço cruzou acima "
            "da Linha Azul (meio da faixa de 15 candles de 1m), com RSI 50-70 "
            "e volume acima de SMA20 x 1,2."
        )
    elif exit_signal:
        signal = "SELL"
        reason = "Saída: candle de 1m fechou cruzando abaixo da Linha Azul (meio da faixa dos últimos 15 candles)."
    elif position:
        signal = "IN_POSITION"
        reason = "Posição LONG aberta; acompanhando stop/alvo, breakeven e Linha Azul."
    else:
        missing = []
        if not (ema_cross or mid_cross):
            missing.append("sem cruzamento de alta da EMA 9/21 ou da Linha Azul")
        if not rsi_ok:
            missing.append("RSI fora de 50-70")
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
        "exit_signal": exit_signal,
        "midline_crossunder": midline_crossunder,
        "breakeven_triggered": breakeven_triggered,
        "breakeven_trigger_price": breakeven_trigger_price,
        "reason": reason,
        "bar_open_time_ms": int(candles[index][0]),
        "close": close,
        "high": high,
        "ema_fast": fast,
        "ema_slow": slow,
        "rsi": rsi,
        "volume": volume,
        "volume_average": volume_average,
        "volume_ratio": volume / volume_average if volume_average > 0 else None,
        "atr": atr,
        "mid_line": mid_line,
        "range_high": range_high,
        "range_low": range_low,
        "ema_cross": ema_cross,
        "mid_cross": mid_cross,
        "rsi_ok": rsi_ok,
        "volume_ok": volume_ok,
        "plan": plan,
        "parameters": {
            "midline_length": MIDLINE_LEN,
            "ema_fast": EMA_FAST_LEN,
            "ema_slow": EMA_SLOW_LEN,
            "rsi_period": RSI_LEN,
            "volume_window": VOLUME_WINDOW,
            "volume_multiplier": VOLUME_MULTIPLIER,
            "atr_period": ATR_LEN,
            "stop_atr_multiplier": STOP_ATR_MULTIPLIER,
            "target_atr_multiplier": TARGET_ATR_MULTIPLIER,
            "use_breakeven": USE_BREAKEVEN,
            "breakeven_target_fraction": BREAKEVEN_TARGET_FRACTION,
            "use_midline_exit": USE_MIDLINE_EXIT,
            "initial_capital": PINE_INITIAL_CAPITAL,
            "position_percent": PINE_POSITION_PERCENT,
            "commission_percent_per_side": PINE_BACKTEST_COMMISSION_PERCENT,
        },
        "execution_mode": "SHADOW_ONLY",
        "long_only": True,
        "spot_short_supported": False,
    }
