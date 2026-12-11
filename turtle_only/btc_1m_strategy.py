"""Combined BTC 1M Pro + CCI/Bollinger Spot strategy.

This ports the repository's existing BTC 1M Pro confirmation and CCI/Bollinger
decision paths into the isolated worker. It produces signals only; no orders.
"""
import os
from math import sqrt

try:
    import btc_1m_pro
except ModuleNotFoundError:
    from turtle_only import btc_1m_pro


def _sma(values, period):
    if len(values) < period:
        return None
    return sum(float(x) for x in values[-period:]) / period


def _bollinger(closes, period=20, deviations=2.6):
    window = [float(x) for x in closes[-period:]]
    middle = sum(window) / period
    variance = sum((x - middle) ** 2 for x in window) / period
    sigma = sqrt(variance)
    return middle, middle + deviations * sigma, middle - deviations * sigma


def _cci_series(candles, period=14):
    typical = [(float(row[2]) + float(row[3]) + float(row[4])) / 3.0 for row in candles]
    values = []
    for end in range(period, len(typical) + 1):
        window = typical[end - period:end]
        mean = sum(window) / period
        mean_deviation = sum(abs(value - mean) for value in window) / period
        values.append((window[-1] - mean) / (0.015 * mean_deviation) if mean_deviation > 0 else 0.0)
    return values


def evaluate(candles, *, adx_min=22.0, volume_factor=1.2, bb_mult=None):
    rows = list(candles or [])
    if len(rows) < 220:
        return {"signal": "WAIT", "ready": False, "reason": "Need at least 220 closed 1m candles", "bars": len(rows)}
    multiplier = min(3.0, max(2.0, float(
        os.getenv("BB_MULT", "2.6") if bb_mult is None else bb_mult
    )))
    pro = btc_1m_pro.evaluate(
        rows, session_candles=rows, adx_min=adx_min, volume_factor=volume_factor
    )
    if not pro.get("ready"):
        return {
            "signal": "WAIT", "ready": False, "confirmed": True,
            "reason": pro.get("reason", "BTC 1M Pro indicators not ready"),
            "btc_1m_pro": pro,
        }

    opens = [float(row[1]) for row in rows]
    highs = [float(row[2]) for row in rows]
    lows = [float(row[3]) for row in rows]
    closes = [float(row[4]) for row in rows]
    volumes = [float(row[5] or 0.0) for row in rows]
    cci_values = _cci_series(rows, 14)
    if len(cci_values) < 3:
        return {"signal": "WAIT", "ready": False, "confirmed": True, "reason": "CCI warmup incomplete"}
    cci_averages = [
        sum(cci_values[i - 2:i + 1]) / 3.0
        for i in range(2, len(cci_values))
    ]
    cci_average = cci_averages[-1]
    cci_previous = cci_averages[-2] if len(cci_averages) >= 2 else None
    bb_mid, bb_upper, bb_lower = _bollinger(closes, 20, multiplier)
    ema9 = btc_1m_pro._ema(closes, 9)
    ema21 = btc_1m_pro._ema(closes, 21)
    rsi14 = btc_1m_pro._rsi_series(closes, 14)[-1]
    volume_average = _sma(volumes, 20)
    volume_ratio = volumes[-1] / volume_average if volume_average and volume_average > 0 else None
    typical = [(highs[i] + lows[i] + closes[i]) / 3.0 for i in range(len(rows) - 20, len(rows))]
    vwap_volumes = volumes[-20:]
    vwap_denominator = sum(vwap_volumes)
    vwap20 = sum(p * v for p, v in zip(typical, vwap_volumes)) / vwap_denominator if vwap_denominator > 0 else None
    close = closes[-1]
    previous_close = closes[-2]
    lower_touch = close <= bb_lower
    upper_touch = close >= bb_upper
    cci_recovering = cci_previous is not None and cci_average > cci_previous
    price_recovering = close > previous_close
    continuation_entry = (
        ema9[-1] > ema21[-1] and close > ema9[-1] and vwap20 is not None
        and close > vwap20 and rsi14 is not None and 50.0 <= rsi14 <= 72.0
        and volume_ratio is not None and volume_ratio >= 1.05 and price_recovering
    )
    pro_buy = pro.get("signal") == "BUY"
    pro_sell = pro.get("signal") == "SELL"
    oversold_band_entry = cci_average <= -60.0 and lower_touch
    recovering_entry = cci_average <= -60.0 and cci_recovering and price_recovering

    if oversold_band_entry or recovering_entry or continuation_entry or pro_buy:
        signal = "BUY"
        if pro_buy and not (oversold_band_entry or recovering_entry or continuation_entry):
            reason = "BUY BTC 1M Pro confirmado: " + str(pro.get("reason", "condições Pro alinhadas."))
        elif oversold_band_entry:
            reason = f"BUY CCI+Bollinger: CCI média {cci_average:.2f} <= -60 e fechamento tocou a banda inferior {bb_lower:.2f}."
        elif recovering_entry:
            reason = f"BUY recuperação: CCI média {cci_average:.2f} <= -60, CCI e preço subindo no candle fechado."
        else:
            reason = "BUY continuação: EMA9>EMA21, preço acima de EMA9/VWAP20, RSI14 50–72, volume >=1,05x e candle positivo."
    elif cci_average >= 100.0 or upper_touch or pro_sell:
        signal = "SELL"
        if pro_sell and cci_average < 100.0 and not upper_touch:
            reason = "SELL BTC 1M Pro confirmado: " + str(pro.get("reason", "condições Pro alinhadas."))
        else:
            trigger = "CCI >= +100" if cci_average >= 100.0 else "banda superior Bollinger"
            reason = f"SELL CCI+Bollinger: saída da posição comprada por {trigger}."
    else:
        signal = "WAIT"
        blockers = []
        if cci_average > -60.0:
            blockers.append(f"CCI {cci_average:.2f} acima da zona de compra -60")
        elif not lower_touch and not (cci_recovering and price_recovering):
            blockers.append("aguardando toque na banda inferior ou recuperação confirmada")
        if pro.get("signal") == "WAIT":
            blockers.append(str(pro.get("reason", "BTC 1M Pro sem confirmação")))
        reason = "WAIT CCI+Bollinger + BTC 1M Pro: " + "; ".join(blockers) + "."

    return {
        "signal": signal, "ready": True, "confirmed": True,
        "candle_time": int(rows[-1][0]), "close": close,
        "ema9": ema9[-1], "ema21": ema21[-1], "ema200": pro.get("ema200"),
        "vwap_utc": pro.get("vwap"), "vwap20": vwap20,
        "adx": pro.get("adx14"), "atr": pro.get("atr14"),
        "atr_sma20": pro.get("atr_sma20"), "rsi9": pro.get("rsi9"),
        "rsi14": rsi14, "volume": volumes[-1], "volume_sma20": volume_average,
        "volume_ratio": volume_ratio, "cci14": cci_values[-1],
        "cci_average": cci_average, "cci_average_prev": cci_previous,
        "bollinger_mid": bb_mid, "bollinger_upper": bb_upper,
        "bollinger_lower": bb_lower, "bollinger_mult": multiplier,
        "lower_band_touched": lower_touch, "upper_band_touched": upper_touch,
        "btc_1m_pro": pro, "reason": reason,
    }
