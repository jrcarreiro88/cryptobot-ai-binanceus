"""Confirmed-candle BTC/USD 1-minute strategy matching BTC 1M Pro inputs.

Signals are advisory only. This module never sends exchange orders.
"""
from math import isfinite


def _rma(values, period):
    out = [None] * len(values)
    seed = None
    for i, value in enumerate(values):
        if value is None:
            continue
        if seed is None:
            window = values[max(0, i - period + 1):i + 1]
            if len(window) == period and all(x is not None for x in window):
                seed = sum(window) / period
                out[i] = seed
        else:
            seed = (seed * (period - 1) + value) / period
            out[i] = seed
    return out


def _sma(values, period):
    out = [None] * len(values)
    for i in range(period - 1, len(values)):
        window = values[i - period + 1:i + 1]
        if all(x is not None for x in window):
            out[i] = sum(window) / period
    return out


def _ema(values, period):
    out = [None] * len(values)
    alpha = 2.0 / (period + 1.0)
    previous = None
    for i, value in enumerate(values):
        if previous is None:
            window = values[max(0, i - period + 1):i + 1]
            if len(window) == period:
                previous = sum(window) / period
                out[i] = previous
        else:
            previous = alpha * value + (1.0 - alpha) * previous
            out[i] = previous
    return out


def _validate(candles):
    rows = []
    for row in candles or []:
        if len(row) < 6:
            raise ValueError("Expected OHLCV candles with six fields")
        ts = int(row[0])
        o, h, low, close, volume = map(float, row[1:6])
        if not all(isfinite(x) for x in (o, h, low, close, volume)):
            raise ValueError("Non-finite OHLCV value")
        if min(o, h, low, close) <= 0 or volume < 0 or h < max(o, low, close) or low > min(o, close):
            raise ValueError("Invalid OHLCV candle")
        rows.append((ts, o, h, low, close, volume))
    rows.sort(key=lambda x: x[0])
    if len({r[0] for r in rows}) != len(rows):
        raise ValueError("Duplicate candle timestamps")
    return rows


def evaluate(candles, *, adx_min=22.0, volume_factor=1.2):
    """Evaluate the final fully-closed 1m candle supplied by the caller."""
    rows = _validate(candles)
    if len(rows) < 250:
        return {"signal": "WAIT", "ready": False, "reason": "Need at least 250 closed 1m candles", "bars": len(rows)}
    ts, opens, highs, lows, closes, volumes = zip(*rows)
    n = len(rows)
    ema9, ema21, ema200 = _ema(closes, 9), _ema(closes, 21), _ema(closes, 200)

    gains, losses = [None], [None]
    for i in range(1, n):
        change = closes[i] - closes[i - 1]
        gains.append(max(change, 0.0))
        losses.append(max(-change, 0.0))
    avg_gain, avg_loss = _rma(gains, 9), _rma(losses, 9)
    rsi = [None] * n
    for i in range(n):
        if avg_gain[i] is not None and avg_loss[i] is not None:
            if avg_loss[i] == 0:
                rsi[i] = 100.0 if avg_gain[i] > 0 else 50.0
            else:
                rs = avg_gain[i] / avg_loss[i]
                rsi[i] = 100.0 - (100.0 / (1.0 + rs))

    tr, plus_dm, minus_dm = [None], [None], [None]
    for i in range(1, n):
        tr.append(max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1])))
        up, down = highs[i] - highs[i - 1], lows[i - 1] - lows[i]
        plus_dm.append(up if up > down and up > 0 else 0.0)
        minus_dm.append(down if down > up and down > 0 else 0.0)
    atr = _rma(tr, 14)
    atr_sma20 = _sma(atr, 20)
    sm_tr, sm_plus, sm_minus = _rma(tr, 14), _rma(plus_dm, 14), _rma(minus_dm, 14)
    dx = [None] * n
    for i in range(n):
        if sm_tr[i] and sm_tr[i] > 0 and sm_plus[i] is not None and sm_minus[i] is not None:
            pdi = 100.0 * sm_plus[i] / sm_tr[i]
            mdi = 100.0 * sm_minus[i] / sm_tr[i]
            denom = pdi + mdi
            dx[i] = 100.0 * abs(pdi - mdi) / denom if denom else 0.0
    adx = _rma(dx, 14)
    vol_sma20 = _sma(volumes, 20)

    # VWAP is reset at 00:00 UTC, as in the bot's prior configuration.
    current_day = ts[-1] // 86_400_000
    cumulative_pv = cumulative_volume = 0.0
    for i in range(n):
        if ts[i] // 86_400_000 == current_day:
            typical = (highs[i] + lows[i] + closes[i]) / 3.0
            cumulative_pv += typical * volumes[i]
            cumulative_volume += volumes[i]
    vwap = cumulative_pv / cumulative_volume if cumulative_volume > 0 else None

    i = n - 1
    if any(series[i] is None for series in (ema9, ema21, ema200, rsi, atr, atr_sma20, adx, vol_sma20)) or any(series[i - 1] is None for series in (ema9, ema21)) or vwap is None:
        return {"signal": "WAIT", "ready": False, "reason": "Indicators are warming up", "candle_time": ts[-1]}
    candle_range = highs[i] - lows[i]
    body_ratio = abs(closes[i] - opens[i]) / candle_range if candle_range > 0 else 0.0
    volatility_ok = atr[i] > atr_sma20[i]
    volume_ok = volumes[i] > vol_sma20[i] * float(volume_factor)
    candle_ok = body_ratio > 0.55
    strength_ok = adx[i] > float(adx_min)
    filters_ok = volatility_ok and volume_ok and candle_ok and strength_ok
    crossed_up = ema9[i] > ema21[i] and ema9[i - 1] <= ema21[i - 1]
    crossed_down = ema9[i] < ema21[i] and ema9[i - 1] >= ema21[i - 1]
    buy = crossed_up and closes[i] > vwap and closes[i] > ema200[i] and filters_ok and 53.0 <= rsi[i] <= 75.0
    sell = crossed_down and closes[i] < vwap and closes[i] < ema200[i] and filters_ok and 25.0 <= rsi[i] <= 47.0
    signal = "BUY" if buy else "SELL" if sell else "WAIT"
    return {
        "signal": signal, "ready": True, "confirmed": True, "candle_time": ts[i],
        "close": closes[i], "ema9": ema9[i], "ema21": ema21[i], "ema200": ema200[i],
        "vwap_utc": vwap, "adx": adx[i], "atr": atr[i], "atr_sma20": atr_sma20[i],
        "volume": volumes[i], "volume_sma20": vol_sma20[i], "rsi9": rsi[i],
        "body_ratio": body_ratio, "filters_ok": filters_ok,
        "reason": "BTC 1M Pro confirmed BUY" if buy else "BTC 1M Pro confirmed SELL" if sell else "No confirmed BTC 1M Pro signal",
    }
