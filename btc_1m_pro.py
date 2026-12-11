"""BTC 1-minute confirmation strategy inspired by the user's Pine Script.

Only completed OHLCV candles are accepted. VWAP is anchored to the UTC day,
which is the explicit session convention used by this service.
"""
from math import isfinite
import os

import bnf_elastic


def _ema(values, period):
    if len(values) < period:
        return []
    alpha = 2.0 / (period + 1.0)
    out = [float(values[0])]
    for value in values[1:]:
        out.append(alpha * float(value) + (1.0 - alpha) * out[-1])
    return out


def _sma(values, period):
    out = [None] * len(values)
    rolling = 0.0
    for i, value in enumerate(values):
        rolling += float(value)
        if i >= period:
            rolling -= float(values[i - period])
        if i >= period - 1:
            out[i] = rolling / period
    return out


def _rma(values, period):
    """Wilder RMA; None entries do not count toward its seed window."""
    out = [None] * len(values)
    seed = []
    current = None
    for i, value in enumerate(values):
        if value is None:
            continue
        value = float(value)
        if current is None:
            seed.append(value)
            if len(seed) == period:
                current = sum(seed) / period
                out[i] = current
        else:
            current = (current * (period - 1) + value) / period
            out[i] = current
    return out


def _rsi_series(closes, period):
    gains = [None]
    losses = [None]
    for i in range(1, len(closes)):
        change = closes[i] - closes[i - 1]
        gains.append(max(change, 0.0))
        losses.append(max(-change, 0.0))
    avg_gain = _rma(gains, period)
    avg_loss = _rma(losses, period)
    out = [None] * len(closes)
    for i, (gain, loss) in enumerate(zip(avg_gain, avg_loss)):
        if gain is None or loss is None:
            continue
        if loss == 0:
            out[i] = 100.0 if gain > 0 else 50.0
        else:
            out[i] = 100.0 - 100.0 / (1.0 + gain / loss)
    return out


def _adx_series(highs, lows, closes, di_period=14, adx_period=14):
    true_range, plus_dm, minus_dm = [], [], []
    for i in range(len(closes)):
        if i == 0:
            true_range.append(highs[i] - lows[i])
            plus_dm.append(0.0)
            minus_dm.append(0.0)
            continue
        up_move = highs[i] - highs[i - 1]
        down_move = lows[i - 1] - lows[i]
        true_range.append(max(
            highs[i] - lows[i],
            abs(highs[i] - closes[i - 1]),
            abs(lows[i] - closes[i - 1]),
        ))
        plus_dm.append(up_move if up_move > down_move and up_move > 0 else 0.0)
        minus_dm.append(down_move if down_move > up_move and down_move > 0 else 0.0)

    atr = _rma(true_range, di_period)
    plus_sm = _rma(plus_dm, di_period)
    minus_sm = _rma(minus_dm, di_period)
    plus_di, minus_di, dx = [], [], []
    for a, p, m in zip(atr, plus_sm, minus_sm):
        if a is None or a <= 0 or p is None or m is None:
            plus_di.append(None)
            minus_di.append(None)
            dx.append(None)
            continue
        pdi = 100.0 * p / a
        mdi = 100.0 * m / a
        plus_di.append(pdi)
        minus_di.append(mdi)
        dx.append(100.0 * abs(pdi - mdi) / max(pdi + mdi, 1e-12))
    adx = _rma(dx, adx_period)
    return atr, plus_di, minus_di, adx


def _utc_day(timestamp_ms):
    return int(timestamp_ms) // 86_400_000


def _session_vwap(session_candles, last_closed_timestamp):
    day = _utc_day(last_closed_timestamp)
    numerator = denominator = 0.0
    for candle in session_candles:
        timestamp, _, high, low, close, volume = candle[:6]
        if int(timestamp) > int(last_closed_timestamp) or _utc_day(timestamp) != day:
            continue
        typical = (float(high) + float(low) + float(close)) / 3.0
        vol = float(volume or 0.0)
        numerator += typical * vol
        denominator += vol
    return numerator / denominator if denominator > 0 else None


def confirms_direction(direction, strategy_result):
    """Fail closed when the BTC-specific confirmation is absent or disagrees."""
    return strategy_result is not None and strategy_result.get("signal") == direction


def _evaluate_base(closed_candles, session_candles=None, adx_min=22.0, volume_factor=1.2):
    """Evaluate the BTC 1M Pro conditions on completed candles only."""
    rows = list(closed_candles or [])
    if len(rows) < 220:
        return {
            "signal": "WAIT",
            "ready": False,
            "reason": f"BTC 1M Pro: precisa de pelo menos 220 candles fechados; recebeu {len(rows)}.",
            "confirmed": True,
        }

    normalized = []
    for row in rows:
        if len(row) < 6:
            raise ValueError("BTC 1M Pro requires OHLCV rows with six fields.")
        timestamp, open_, high, low, close, volume = row[:6]
        values = [float(open_), float(high), float(low), float(close), float(volume or 0.0)]
        if not all(isfinite(v) for v in values):
            raise ValueError("BTC 1M Pro received Non-finite OHLCV values.")
        o, h, l, c, v = values
        if h < max(o, c, l) or l > min(o, c, h) or v < 0:
            raise ValueError("BTC 1M Pro received invalid OHLCV values.")
        normalized.append([int(timestamp), o, h, l, c, v])

    timestamps = [r[0] for r in normalized]
    if any(timestamps[i] <= timestamps[i - 1] for i in range(1, len(timestamps))):
        raise ValueError("Duplicate or out-of-order BTC 1M Pro candle timestamps are not allowed.")

    opens = [r[1] for r in normalized]
    highs = [r[2] for r in normalized]
    lows = [r[3] for r in normalized]
    closes = [r[4] for r in normalized]
    volumes = [r[5] for r in normalized]

    ema9 = _ema(closes, 9)
    ema21 = _ema(closes, 21)
    ema200 = _ema(closes, 200)
    rsi9 = _rsi_series(closes, 9)
    atr14, di_plus, di_minus, adx14 = _adx_series(highs, lows, closes)
    # At the current point there are 20 valid ATR values; the earlier placeholders
    # are never part of this trailing SMA window after the minimum history gate.
    atr_sma20 = _sma([x if x is not None else 0.0 for x in atr14], 20)
    volume_sma20 = _sma(volumes, 20)

    i = len(normalized) - 1
    prev = i - 1
    session = session_candles if session_candles is not None else normalized
    vwap = _session_vwap(session, timestamps[i])
    candle_range = highs[i] - lows[i]
    body_ratio = abs(closes[i] - opens[i]) / candle_range if candle_range > 0 else 0.0
    volume_avg = volume_sma20[i]
    atr_avg = atr_sma20[i]

    ready = all(x is not None for x in (
        ema9[prev], ema9[i], ema21[prev], ema21[i], ema200[i], rsi9[i],
        atr14[i], atr_avg, adx14[i], volume_avg, vwap,
        di_plus[i], di_minus[i],
    ))
    if not ready:
        return {
            "signal": "WAIT",
            "ready": False,
            "reason": "BTC 1M Pro: indicadores ainda sem histórico suficiente ou VWAP sem volume.",
            "confirmed": True,
        }

    # Match the user's Pine Script: require an actual EMA9/EMA21 crossover
    # on this confirmed candle, not merely an already-established relationship.
    cross_up = ema9[prev] <= ema21[prev] and ema9[i] > ema21[i]
    cross_down = ema9[prev] >= ema21[prev] and ema9[i] < ema21[i]
    strong_trend = adx14[i] > float(adx_min)
    good_volatility = atr14[i] > atr_avg
    strong_volume = volume_avg > 0 and volumes[i] > volume_avg * float(volume_factor)
    convincing_candle = candle_range > 0 and body_ratio > 0.55
    rsi_buy = 53.0 < rsi9[i] < 75.0
    rsi_sell = 25.0 < rsi9[i] < 47.0

    buy_checks = {
        "ema9_above_ema21": cross_up,
        "close_above_vwap": closes[i] > vwap,
        "close_above_ema200": closes[i] > ema200[i],
        "adx_above_min": strong_trend,
        "atr_above_its_sma20": good_volatility,
        "volume_above_sma20_x_factor": strong_volume,
        "candle_body_ratio_above_055": convincing_candle,
        "rsi_between_53_and_75": rsi_buy,
    }
    sell_checks = {
        "ema9_below_ema21": cross_down,
        "close_below_vwap": closes[i] < vwap,
        "close_below_ema200": closes[i] < ema200[i],
        "adx_above_min": strong_trend,
        "atr_above_its_sma20": good_volatility,
        "volume_above_sma20_x_factor": strong_volume,
        "candle_body_ratio_above_055": convincing_candle,
        "rsi_between_25_and_47": rsi_sell,
    }
    if all(buy_checks.values()):
        signal = "BUY"
        reason = (
            "BTC 1M Pro BUY confirmado no fechamento: EMA9 acima da EMA21, "
            "VWAP, EMA200, ADX, ATR, volume, candle e RSI alinhados."
        )
    elif all(sell_checks.values()):
        signal = "SELL"
        reason = (
            "BTC 1M Pro SELL confirmado no fechamento: EMA9 abaixo da EMA21, "
            "VWAP, EMA200, ADX, ATR, volume, candle e RSI alinhados."
        )
    else:
        signal = "WAIT"
        if ema9[i] > ema21[i]:
            failed = [name for name, ok in buy_checks.items() if not ok]
        elif ema9[i] < ema21[i]:
            failed = [name for name, ok in sell_checks.items() if not ok]
        else:
            failed = ["ema9_equal_ema21"]
        reason = (
            "BTC 1M Pro WAIT: sem cruzamento confirmado ou filtros incompletos ("
            + ", ".join(failed[:5]) + ")."
        )

    return {
        "signal": signal,
        "ready": True,
        "confirmed": True,
        "session_vwap_anchor": "UTC day",
        "close": closes[i],
        "ema9": ema9[i],
        "ema21": ema21[i],
        "ema200": ema200[i],
        "vwap": vwap,
        "di_plus": di_plus[i],
        "di_minus": di_minus[i],
        "adx14": adx14[i],
        "atr14": atr14[i],
        "atr_sma20": atr_avg,
        "volume": volumes[i],
        "volume_sma20": volume_avg,
        "volume_ratio": volumes[i] / volume_avg if volume_avg > 0 else None,
        "body_ratio": body_ratio,
        "rsi9": rsi9[i],
        "cross_up": cross_up,
        "cross_down": cross_down,
        "buy_checks": buy_checks,
        "sell_checks": sell_checks,
        "reason": reason,
        "candle_time": int(timestamps[i] / 1000),
    }



def evaluate(closed_candles, session_candles=None, adx_min=22.0, volume_factor=1.2):
    """Combine the existing BTC 1M Pro setup with an opt-in BNF Elastic path.

    BNF_ELASTIC_ENABLED defaults to false so a new mean-reversion rule cannot
    silently begin placing real orders before historical validation.
    """
    result = _evaluate_base(
        closed_candles, session_candles=session_candles,
        adx_min=adx_min, volume_factor=volume_factor,
    )
    if os.getenv("BNF_ELASTIC_ENABLED", "false").strip().lower() != "true":
        return result

    bnf = bnf_elastic.evaluate(closed_candles)
    result["bnf_elastic"] = bnf
    result["strategy_source"] = "btc_1m_pro"
    if bnf.get("ready") and bnf.get("signal") in ("BUY", "SELL"):
        result.update({
            "signal": bnf["signal"],
            "ready": True,
            "confirmed": True,
            "reason": bnf["reason"],
            "strategy_source": "bnf_elastic",
        })
    return result
