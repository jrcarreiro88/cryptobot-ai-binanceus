"""Closed-candle BTC day-trading signals. No look-ahead; all inputs must be closed OHLCV bars."""
from math import isfinite


def ema(values, period):
    if len(values) < period:
        return None
    alpha = 2.0 / (period + 1)
    value = sum(values[:period]) / period
    for x in values[period:]:
        value = alpha * x + (1 - alpha) * value
    return value


def rsi(values, period=14):
    if len(values) <= period:
        return None
    changes = [values[i] - values[i-1] for i in range(1, len(values))]
    gains = [max(x, 0.0) for x in changes]
    losses = [max(-x, 0.0) for x in changes]
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    for i in range(period, len(changes)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period
    if avg_loss == 0:
        return 100.0
    return 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)


def atr(candles, period=14):
    if len(candles) < period + 1:
        return None
    trs = []
    for i in range(1, len(candles)):
        h, lo, prev = float(candles[i][2]), float(candles[i][3]), float(candles[i-1][4])
        trs.append(max(h-lo, abs(h-prev), abs(lo-prev)))
    value = sum(trs[:period]) / period
    for tr in trs[period:]:
        value = (value * (period-1) + tr) / period
    return value


def macd_hist(values):
    if len(values) < 35:
        return None
    fast, slow = [], []
    def series(vals, period):
        a = 2/(period+1)
        out = [sum(vals[:period])/period]
        for v in vals[period:]:
            out.append(a*v+(1-a)*out[-1])
        return [None]*(period-1)+out
    f, s = series(values, 12), series(values, 26)
    line = [None if x is None or y is None else x-y for x,y in zip(f,s)]
    valid = [x for x in line if x is not None]
    sig = series(valid, 9)
    if len(sig) < 2:
        return None
    return valid[-1] - sig[-1]


def analyze(closed_5m, closed_15m):
    """Return deterministic signal/diagnostics using completed bars only."""
    if len(closed_5m) < 60 or len(closed_15m) < 60:
        return {"signal":"HOLD","reason":"Aguardando pelo menos 60 candles fechados por período."}
    c5 = [float(c[4]) for c in closed_5m]
    c15 = [float(c[4]) for c in closed_15m]
    e9, e21 = ema(c5[-100:],9), ema(c5[-100:],21)
    t9, t21 = ema(c15[-100:],9), ema(c15[-100:],21)
    rv, av, mh = rsi(c5[-100:]), atr(closed_5m[-100:]), macd_hist(c5[-100:])
    last = closed_5m[-1]
    price, volume = float(last[4]), float(last[5] or 0)
    prior_volumes = [float(c[5] or 0) for c in closed_5m[-21:-1]]
    avg_volume = sum(prior_volumes)/len(prior_volumes) if prior_volumes else 0
    # Session VWAP from available current UTC-day 5m bars (bounded to 288).
    session = closed_5m[-288:]
    vol_sum = sum(float(c[5] or 0) for c in session)
    vwap = (sum(((float(c[2])+float(c[3])+float(c[4]))/3)*float(c[5] or 0) for c in session)/vol_sum) if vol_sum else price
    values = [e9,e21,t9,t21,rv,av,mh,price]
    if not all(x is not None and isfinite(x) for x in values):
        return {"signal":"HOLD","reason":"Indicadores ainda indisponíveis."}
    buy = e9 > e21 and t9 > t21 and 48 <= rv <= 68 and mh > 0 and price > vwap and avg_volume > 0 and volume >= avg_volume*1.10
    diagnostics = {"price":price,"ema9_5m":e9,"ema21_5m":e21,"ema9_15m":t9,"ema21_15m":t21,
                   "rsi14":rv,"atr14":av,"macd_hist":mh,"vwap":vwap,"volume_ratio":volume/avg_volume if avg_volume else 0}
    return {"signal":"BUY" if buy else "HOLD",
            "reason":"Tendência 5m/15m, RSI, MACD, VWAP e volume confirmados." if buy else "Confluência de entrada incompleta.",
            **diagnostics}
