import json
import logging
import os
import signal
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import ccxt

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", stream=sys.stdout)
log = logging.getLogger("cryptobot")

import live_execution
import candlestick_patterns
import btc_1m_pro
import turtle_trading
import turtle_exchange_filters

LIVE_TRADING = os.getenv("LIVE_TRADING", "false").lower() == "true"
STRATEGY_MODE = os.getenv("STRATEGY_MODE", "turtle").strip().lower()
if STRATEGY_MODE not in {"turtle", "legacy"}:
    raise RuntimeError("STRATEGY_MODE must be turtle or legacy.")
VALIDATE_PRIVATE_API = os.getenv("VALIDATE_PRIVATE_API", "false").lower() == "true"
if STRATEGY_MODE == "turtle" and (LIVE_TRADING or VALIDATE_PRIVATE_API):
    raise RuntimeError("Turtle live/private validation is not enabled: the dedicated executor is not yet integrated with strategy-state, protective-stop and account-balance reconciliation. No legacy executor or funding routine will be called.")
if LIVE_TRADING and os.getenv("PAPER_TRADING", "false").lower() == "true":
    raise RuntimeError("Set PAPER_TRADING=false when LIVE_TRADING=true.")
if not LIVE_TRADING and os.getenv("PAPER_TRADING", "true").lower() != "true":
    raise RuntimeError("Paper mode requires PAPER_TRADING=true.")

SYMBOLS = [s.strip() for s in os.getenv("SYMBOLS", "BTC/USD").split(",") if s.strip()]
if LIVE_TRADING:
    # Live execution is deliberately restricted to BTC/USD.
    SYMBOLS = ["BTC/USD"]
TIMEFRAMES = ("1m",)
# Poll the 1m feed frequently so a just-closed candle is evaluated before the next one closes.
SCAN_SECONDS = max(3, min(15, int(os.getenv("SCAN_INTERVAL_SECONDS", "5"))))
MAX_POSITION = max(1.0, float(os.getenv("MAX_POSITION_USD", "5")))
MAX_TOTAL_EXPOSURE = max(MAX_POSITION, float(os.getenv("MAX_TOTAL_EXPOSURE_USD", "25")))
START_BALANCE = max(1.0, float(os.getenv("PAPER_BALANCE_USD", "25")))
DAILY_LOSS_LIMIT = max(0.0, float(os.getenv("DAILY_LOSS_LIMIT_USD", "10")))
BTC_1M_PRO_ADX_MIN = max(0.0, float(os.getenv("BTC_1M_PRO_ADX_MIN", "18")))
BTC_1M_PRO_VOLUME_FACTOR = max(0.1, float(os.getenv("BTC_1M_PRO_VOLUME_FACTOR", "1.05")))
# Bollinger width tuned for more frequent 1m setups; hard-clamped to 2.0-3.0.
BB_MULT = min(3.0, max(2.0, float(os.getenv("BB_MULT", "2.0"))))

STATE_PATH = Path(os.getenv("STATE_PATH", "/data/state.json"))
EVENT_PATH = Path(os.getenv("EVENT_PATH", "/data/events.jsonl"))
LIVE_TRADE_PERMISSION_OK = False
LIVE_TRADE_PERMISSION_ERROR = None
WORKER_HEARTBEAT_AT = None
WORKER_STARTED_AT = None
running = True

def stop(*_):
    global running
    running = False

try:
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
except ValueError:
    # The dashboard launches this paper worker in a background thread.
    pass

def ema(values, period):
    if len(values) < period:
        return None
    alpha = 2 / (period + 1)
    result = values[0]
    for value in values[1:]:
        result = alpha * value + (1 - alpha) * result
    return result

def rsi(closes, period=14):
    if len(closes) <= period:
        return None
    changes = [closes[i] - closes[i-1] for i in range(1, len(closes))]
    gains = sum(max(x, 0) for x in changes[-period:]) / period
    losses = sum(max(-x, 0) for x in changes[-period:]) / period
    if losses == 0:
        return 100.0
    return 100 - (100 / (1 + gains / losses))

def candle_reading(c):
    """Interpret one completed OHLCV candle in plain trading-language terms."""
    o, h, low, close = map(float, (c[1], c[2], c[3], c[4]))
    body = abs(close - o)
    span = max(h - low, 1e-12)
    upper = h - max(o, close)
    lower = min(o, close) - low
    body_ratio = body / span

    if body_ratio < 0.10:
        pattern = "doji"
        meaning = "Indecisão: abertura e fechamento ficaram muito próximos."
    elif lower > body * 2 and upper < body:
        pattern = "hammer" if close >= o else "hanging_man"
        meaning = "Pavio inferior longo: o preço caiu e foi recuperado antes do fechamento."
    elif upper > body * 2 and lower < body:
        pattern = "shooting_star" if close <= o else "inverted_hammer"
        meaning = "Pavio superior longo: o preço subiu e recuou antes do fechamento."
    elif close > o:
        pattern = "bullish"
        meaning = "Candle comprador: fechou acima da abertura."
    elif close < o:
        pattern = "bearish"
        meaning = "Candle vendedor: fechou abaixo da abertura."
    else:
        pattern = "doji"
        meaning = "Indecisão: abertura e fechamento ficaram muito próximos."

    if close > o:
        color = "verde"
    elif close < o:
        color = "vermelho"
    else:
        color = "neutro"
    return {"pattern": pattern, "color": color, "meaning": meaning,
            "body_ratio": round(body_ratio, 3),
            "upper_wick_ratio": round(upper / span, 3),
            "lower_wick_ratio": round(lower / span, 3)}

def candle_pattern(c):
    return candle_reading(c)["pattern"]

def interpret_sequence(closed):
    """Describe the recent candle sequence without treating any pattern as certainty."""
    recent = closed[-5:]
    readings = [candle_reading(c) for c in recent]
    bullish = sum(1 for c in recent if float(c[4]) > float(c[1]))
    bearish = sum(1 for c in recent if float(c[4]) < float(c[1]))
    first_close, last_close = float(recent[0][4]), float(recent[-1][4])
    if bullish >= 4 and last_close > first_close:
        dominance = "compradores prevalecendo na sequência recente"
    elif bearish >= 4 and last_close < first_close:
        dominance = "vendedores prevalecendo na sequência recente"
    elif bullish > bearish and last_close > first_close:
        dominance = "vantagem recente dos compradores, ainda sem domínio absoluto"
    elif bearish > bullish and last_close < first_close:
        dominance = "vantagem recente dos vendedores, ainda sem domínio absoluto"
    else:
        dominance = "disputa equilibrada ou consolidação"

    latest = readings[-1]
    patterns = []
    if len(closed) >= 2:
        prev, cur = closed[-2], closed[-1]
        prev_o, prev_c = float(prev[1]), float(prev[4])
        cur_o, cur_c = float(cur[1]), float(cur[4])
        if prev_c < prev_o and cur_c > cur_o and cur_o <= prev_c and cur_c >= prev_o:
            patterns.append("engolfo_de_alta")
        elif prev_c > prev_o and cur_c < cur_o and cur_o >= prev_c and cur_c <= prev_o:
            patterns.append("engolfo_de_baixa")

    if patterns == ["engolfo_de_alta"]:
        pattern_meaning = "Engolfo de alta: o corpo comprador envolveu o corpo vendedor anterior; possível pressão compradora."
    elif patterns == ["engolfo_de_baixa"]:
        pattern_meaning = "Engolfo de baixa: o corpo vendedor envolveu o corpo comprador anterior; possível pressão vendedora."
    else:
        pattern_meaning = latest["meaning"]

    # Recent range is a contextual zone, not a guaranteed support/resistance level.
    recent_lows = [float(c[3]) for c in closed[-20:]]
    recent_highs = [float(c[2]) for c in closed[-20:]]
    low_zone, high_zone = min(recent_lows), max(recent_highs)
    last_close = float(closed[-1][4])
    near_support = abs(last_close - low_zone) / max(last_close, 1e-12) < 0.003
    near_resistance = abs(high_zone - last_close) / max(last_close, 1e-12) < 0.003
    if near_support:
        zone = "preço próximo da mínima recente; possível zona de suporte a confirmar"
    elif near_resistance:
        zone = "preço próximo da máxima recente; possível zona de resistência a confirmar"
    else:
        zone = "preço entre as extremidades da faixa recente; sem teste claro de suporte/resistência"

    return {
        "recent_candle_readings": readings,
        "dominance": dominance,
        "sequence_pattern": patterns[0] if patterns else "none",
        "sequence_meaning": pattern_meaning,
        "price_zone": zone,
        "possible_scenario": "continuação ou reversão ainda precisa de confirmação; aguardar novos candles fechados"
    }

def detect_candlestick_patterns(closed):
    """Detect common one-, two- and three-candle formations from completed OHLC bars."""
    def parts(x):
        o, h, low, cl = map(float, (x[1], x[2], x[3], x[4]))
        span = max(h - low, 1e-12)
        body = abs(cl - o)
        return o, h, low, cl, body, span, h - max(o, cl), min(o, cl) - low
    found = []
    a = parts(closed[-1])
    o, h, lo, cl, body, span, up, down = a
    if body / span <= 0.10:
        found.append("doji")
        if down / span >= 0.60: found.append("dragonfly_doji")
        if up / span >= 0.60: found.append("gravestone_doji")
        if up / span >= 0.25 and down / span >= 0.25: found.append("long_legged_doji")
    elif body / span <= 0.30 and up / span >= 0.20 and down / span >= 0.20:
        found.append("spinning_top")
    if body / span >= 0.90: found.append("bullish_marubozu" if cl > o else "bearish_marubozu")
    if down >= 2 * max(body, 1e-12) and up <= body * 0.5:
        found.append("lower_wick_rejection")
    if up >= 2 * max(body, 1e-12) and down <= body * 0.5:
        found.append("upper_wick_rejection")

    if len(closed) >= 2:
        p = parts(closed[-2])
        po, ph, pl, pc, pb = p[:5]
        # Engulfing and harami use real bodies, not candle shadows.
        if pc < po and cl > o and o <= pc and cl >= po: found.append("bullish_engulfing")
        if pc > po and cl < o and o >= pc and cl <= po: found.append("bearish_engulfing")
        if pc < po and cl > o and min(o, cl) >= min(po, pc) and max(o, cl) <= max(po, pc): found.append("bullish_harami")
        if pc > po and cl < o and min(o, cl) >= min(po, pc) and max(o, cl) <= max(po, pc): found.append("bearish_harami")
        midpoint = (po + pc) / 2
        if pc < po and cl > o and cl > midpoint and o <= pc: found.append("piercing_line")
        if pc > po and cl < o and cl < midpoint and o >= pc: found.append("dark_cloud_cover")
        tol = max((ph - pl) * 0.08, abs(pc) * 0.0005)
        if abs(pl - lo) <= tol and pc < po and cl > o: found.append("tweezer_bottom")
        if abs(ph - h) <= tol and pc > po and cl < o: found.append("tweezer_top")
        if h < ph and lo > pl: found.append("inside_bar")
        if h > ph and lo < pl: found.append("outside_bar")

    if len(closed) >= 3:
        x, y, z = [parts(q) for q in closed[-3:]]
        xo, xh, xl, xc, xb = x[:5]
        yo, yh, yl, yc, yb = y[:5]
        zo, zh, zl, zc, zb = z[:5]
        if xc < xo and yb < xb * 0.6 and zc > zo and zc > (xo + xc) / 2:
            found.append("morning_star")
        if xc > xo and yb < xb * 0.6 and zc < zo and zc < (xo + xc) / 2:
            found.append("evening_star")
        if all(q[3] > q[0] for q in (x, y, z)) and z[3] > y[3] > x[3]:
            found.append("three_white_soldiers")
        if all(q[3] < q[0] for q in (x, y, z)) and z[3] < y[3] < x[3]:
            found.append("three_black_crows")
        if x[3] < x[0] and y[4] < x[4] and z[3] > z[0] and z[3] > (x[0] + x[3]) / 2:
            found.append("three_inside_up")
        if x[3] > x[0] and y[4] < x[4] and z[3] < z[0] and z[3] < (x[0] + x[3]) / 2:
            found.append("three_inside_down")
    return found


def calculate_indicators(closed):
    """Calculate closed-candle trend, momentum, volatility and volume indicators."""
    highs = [float(c[2]) for c in closed]
    lows = [float(c[3]) for c in closed]
    closes = [float(c[4]) for c in closed]
    volumes = [float(c[5] or 0) for c in closed]

    def ema_series(values, period):
        if len(values) < period:
            return []
        alpha = 2.0 / (period + 1.0)
        out = [sum(values[:period]) / period]
        for value in values[period:]:
            out.append(alpha * value + (1.0 - alpha) * out[-1])
        return out

    def wilder(values, period):
        if len(values) < period:
            return []
        out = [sum(values[:period]) / period]
        for value in values[period:]:
            out.append((out[-1] * (period - 1) + value) / period)
        return out

    ema9 = ema_series(closes, 9)
    ema20 = ema_series(closes, 20)
    ema21 = ema_series(closes, 21)
    ema50 = ema_series(closes, 50)
    changes = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
    gains = [max(x, 0.0) for x in changes]
    losses = [max(-x, 0.0) for x in changes]
    avg_gains = wilder(gains, 14)
    avg_losses = wilder(losses, 14)
    rsi_value = None
    if avg_gains and avg_losses:
        rsi_value = 100.0 if avg_losses[-1] == 0 else 100.0 - 100.0 / (1.0 + avg_gains[-1] / avg_losses[-1])

    tr = []
    plus_dm = []
    minus_dm = []
    for i in range(1, len(closed)):
        up_move = highs[i] - highs[i - 1]
        down_move = lows[i - 1] - lows[i]
        tr.append(max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1])))
        plus_dm.append(up_move if up_move > down_move and up_move > 0 else 0.0)
        minus_dm.append(down_move if down_move > up_move and down_move > 0 else 0.0)
    atr_series = wilder(tr, 14)
    atr_value = atr_series[-1] if atr_series else None
    adx_value = None
    if atr_series and len(plus_dm) >= 14:
        plus_sm = wilder(plus_dm, 14)
        minus_sm = wilder(minus_dm, 14)
        dx = []
        offset = len(tr) - len(plus_sm)
        for j, atr in enumerate(atr_series):
            idx = j + offset
            if atr <= 0:
                continue
            pdi = 100.0 * plus_sm[j] / atr
            mdi = 100.0 * minus_sm[j] / atr
            dx.append(100.0 * abs(pdi - mdi) / max(pdi + mdi, 1e-12))
        adx_sm = wilder(dx, 14)
        adx_value = adx_sm[-1] if adx_sm else (sum(dx[-14:]) / len(dx[-14:]) if dx else None)

    macd_line = signal_line = macd_hist = macd_hist_prev = None
    fast_ema, slow_ema = ema_series(closes, 12), ema_series(closes, 26)
    if fast_ema and slow_ema:
        # Align both EMA series to their common trailing window.
        common = min(len(fast_ema), len(slow_ema))
        macd_values = [fast_ema[-common + i] - slow_ema[-common + i] for i in range(common)]
        signal_values = ema_series(macd_values, 9)
        if signal_values:
            macd_line = macd_values[-1]
            signal_line = signal_values[-1]
            macd_hist = macd_line - signal_line
            if len(signal_values) >= 2:
                macd_hist_prev = macd_values[-2] - signal_values[-2]

    bb_mid = sum(closes[-20:]) / 20.0 if len(closes) >= 20 else None
    bb_upper = bb_lower = None
    if bb_mid is not None:
        variance = sum((x - bb_mid) ** 2 for x in closes[-20:]) / 20.0
        deviation = variance ** 0.5
        bb_upper, bb_lower = bb_mid + BB_MULT * deviation, bb_mid - BB_MULT * deviation

    volume_avg = sum(volumes[-20:]) / 20.0 if len(volumes) >= 20 else None
    volume_ratio = volumes[-1] / volume_avg if volume_avg and volume_avg > 0 else None
    typical = [(highs[i] + lows[i] + closes[i]) / 3.0 for i in range(max(0, len(closed) - 20), len(closed))]
    vwap_volumes = volumes[-len(typical):]
    vwap_denominator = sum(vwap_volumes)
    vwap_value = (sum(p * v for p, v in zip(typical, vwap_volumes)) / vwap_denominator
                  if vwap_denominator > 0 else None)

    last = closes[-1]
    trend = "bullish" if ema20 and ema50 and ema20[-1] > ema50[-1] and last > ema20[-1] else (
        "bearish" if ema20 and ema50 and ema20[-1] < ema50[-1] and last < ema20[-1] else "neutral")
    cci = calculate_cci(closed, period=14, average_period=3, average_type=1)
    return {
        **cci,
        "ema9": ema9[-1] if ema9 else None, "ema9_prev": ema9[-2] if len(ema9) >= 2 else None, "ema20": ema20[-1] if ema20 else None,
        "ema21": ema21[-1] if ema21 else None, "ema50": ema50[-1] if ema50 else None,
        "trend": trend, "rsi14": rsi_value, "macd": macd_line,
        "macd_signal": signal_line, "macd_histogram": macd_hist,
        "macd_histogram_prev": macd_hist_prev,
        "atr14": atr_value, "adx14": adx_value, "volume_sma20": volume_avg,
        "volume_ratio": volume_ratio, "volume_confirmed": bool(volume_ratio is not None and volume_ratio >= 1.05),
        "vwap20": vwap_value, "bollinger_mid": bb_mid,
        "bollinger_upper": bb_upper, "bollinger_lower": bb_lower, "bollinger_mult": BB_MULT, "close": last, "previous_close": closes[-2] if len(closes) >= 2 else None,
        "close_above_vwap": bool(vwap_value is not None and last > vwap_value),
    }


def calculate_cci(closed, period=14, average_period=3, average_type=1):
    """CCI(14) over typical price, smoothed by SMA(3) or EMA(3)."""
    typical = [(float(c[2]) + float(c[3]) + float(c[4])) / 3.0 for c in closed]
    cci_values = []
    for end in range(period, len(typical) + 1):
        window = typical[end - period:end]
        mean = sum(window) / period
        mean_deviation = sum(abs(value - mean) for value in window) / period
        value = (window[-1] - mean) / (0.015 * mean_deviation) if mean_deviation > 0 else 0.0
        cci_values.append(value)
    if len(cci_values) < average_period:
        return {"cci14": None, "cci_average": None, "cci_average_prev": None}
    if average_type == 2:
        alpha = 2.0 / (average_period + 1.0)
        smoothed = [sum(cci_values[:average_period]) / average_period]
        for value in cci_values[average_period:]:
            smoothed.append(alpha * value + (1.0 - alpha) * smoothed[-1])
    else:
        smoothed = [sum(cci_values[i-average_period+1:i+1]) / average_period
                    for i in range(average_period - 1, len(cci_values))]
    return {
        "cci14": cci_values[-1],
        "cci_average": smoothed[-1],
        "cci_average_prev": smoothed[-2] if len(smoothed) >= 2 else None,
        "cci_average_type": "EMA" if average_type == 2 else "SMA",
        "cci_entry_long": -60.0, "cci_exit_long": 100.0,
        "cci_entry_short": 170.0, "cci_exit_short": -100.0,
    }


def multi_timeframe_decision(results, require_1m_confirmation=False):
    """Use CCI(14)/SMA(3) with a two-path pullback/reversal entry for BTC/USD spot."""
    frame = results.get("1m")
    if not frame:
        return {"signal": "WAIT", "reason": "WAIT: dados insuficientes em 1m",
                "votes": {}, "trend": "unknown"}

    ind = frame.get("indicators", {})
    cci_average = ind.get("cci_average")
    cci_previous = ind.get("cci_average_prev")
    close = frame.get("close", ind.get("close"))
    previous_close = frame.get("previous_close")
    lower = ind.get("bollinger_lower")
    upper = ind.get("bollinger_upper")
    middle = ind.get("bollinger_mid")
    if cci_average is None or close is None or lower is None or upper is None:
        return {"signal": "WAIT", "reason": "WAIT: CCI ou bandas de Bollinger indisponíveis",
                "votes": {"BUY": [], "SELL": []}, "trend": "unknown"}

    cci_average = float(cci_average)
    close, lower, upper = float(close), float(lower), float(upper)
    lower_touch = close <= lower
    upper_touch = close >= upper
    cci_recovering = cci_previous is not None and cci_average > float(cci_previous)
    price_recovering = previous_close is not None and close > float(previous_close)

    # Entry path A: a confirmed oversold pullback at the lower Bollinger band.
    # Entry path B: CCI has recovered from -60 or lower AND the latest closed
    # candle has turned upward. This avoids requiring two rare extremes together.
    # BTC 1M Pro is an additional independent BUY/SELL path when fully ready.
    oversold_band_entry = cci_average <= -60.0 and lower_touch
    recovering_entry = cci_average <= -60.0 and cci_recovering and price_recovering
    # Continuation path: trade an established 1m uptrend without requiring extreme oversold CCI.
    # Every condition is evaluated on completed candles.
    ema9 = ind.get("ema9")
    ema21 = ind.get("ema21")
    rsi14 = ind.get("rsi14")
    volume_ratio = ind.get("volume_ratio")
    continuation_entry = (
        ema9 is not None and ema21 is not None and float(ema9) > float(ema21)
        and close > float(ema9) and bool(ind.get("close_above_vwap"))
        and rsi14 is not None and 50.0 <= float(rsi14) <= 72.0
        and volume_ratio is not None and float(volume_ratio) >= 1.05
        and price_recovering
    )
    btc_pro = frame.get("btc_1m_pro") or {}
    btc_pro_ready = bool(btc_pro.get("ready"))
    btc_pro_signal = btc_pro.get("signal") if btc_pro_ready else None
    btc_pro_buy = btc_pro_signal == "BUY"
    btc_pro_sell = btc_pro_signal == "SELL"

    if oversold_band_entry or recovering_entry or continuation_entry or btc_pro_buy:
        signal, trend = "BUY", "bullish"
        if btc_pro_buy and not (oversold_band_entry or recovering_entry or continuation_entry):
            reason = "BUY BTC 1M Pro confirmado: " + str(btc_pro.get("reason", "condições Pro alinhadas."))
        elif oversold_band_entry:
            reason = (f"BUY pullback: CCI média {cci_average:.2f} <= -60 "
                      f"e fechamento {close:.2f} tocou/rompeu banda inferior {lower:.2f}.")
        elif recovering_entry:
            reason = (f"BUY recuperação: CCI média {cci_average:.2f} <= -60, "
                      "CCI e preço subindo no candle fechado.")
        else:
            reason = ("BUY continuação de alta: EMA9 acima da EMA21, preço acima da EMA9/VWAP, "
                      "RSI entre 50 e 72, volume >= 1,05x e candle fechado positivo.")
    # The Pro SELL is a valid exit signal too; live_execution still protects
    # the 2% net target unless its emergency ATR stop requires an earlier exit.
    elif cci_average >= 100.0 or upper_touch or btc_pro_sell:
        signal, trend = "SELL", "bearish"
        if btc_pro_sell and cci_average < 100.0 and not upper_touch:
            reason = "SELL BTC 1M Pro confirmado: " + str(btc_pro.get("reason", "condições Pro alinhadas."))
        else:
            trigger = "CCI >= +100" if cci_average >= 100.0 else "preço na banda superior"
            reason = f"SELL CCI+Bollinger: saída comprada por {trigger}."
    else:
        signal, trend = "WAIT", "neutral"
        blockers = []
        if cci_average > -60.0:
            blockers.append(f"CCI {cci_average:.2f} acima da zona de compra -60")
        elif not lower_touch and not (cci_recovering and price_recovering):
            blockers.append("aguardando toque na banda inferior ou recuperação confirmada de CCI/preço")
        if btc_pro:
            # Surface the exact failed Pro filters (or readiness issue) in the
            # main signal reason instead of hiding them behind a generic WAIT.
            pro_reason = str(btc_pro.get("reason") or "BTC 1M Pro sem diagnóstico disponível")
            if not btc_pro_ready or btc_pro_signal == "WAIT":
                blockers.append(pro_reason)
        reason = "WAIT CCI+Bollinger: " + "; ".join(blockers) + "."

    return {
        "signal": signal, "reason": reason,
        "votes": {side: (["1m"] if signal == side else []) for side in ("BUY", "SELL")},
        "pattern_votes": {"BUY": [], "SELL": []}, "trend": trend,
        "timeframe_trends": {"1m": ind.get("trend", "neutral")},
        "volume_confirmed": bool(ind.get("volume_confirmed")),
        "cci": {"value": ind.get("cci14"), "average": cci_average,
                "average_type": ind.get("cci_average_type", "SMA"),
                "long_entry": -60.0, "long_exit": 100.0,
                "short_entry": 170.0, "short_exit": -100.0,
                "short_trading_supported": False},
        "bollinger": {"mid": middle, "upper": upper,
                      "lower": lower, "multiplier": ind.get("bollinger_mult", BB_MULT),
                      "period": 20, "lower_touched": lower_touch,
                      "upper_touched": upper_touch,
                      "cci_recovering": cci_recovering,
                      "price_recovering": price_recovering},
        "atr_1m": ind.get("atr14"),
        "one_minute_confirmation_required": False, "one_minute_confirmed": True,
    }

def closed_ohlcv_candles(candles, timeframe_ms=60_000, now_ms=None):
    """Keep only candles whose full interval has ended; never drop a closed last row."""
    now = int(time.time() * 1000) if now_ms is None else int(now_ms)
    return [
        candle for candle in (candles or [])
        if len(candle) >= 6 and int(candle[0]) + int(timeframe_ms) <= now
    ]


def analyze(candles):
    # Use timestamps, not list position: Binance.US may return the latest bar already closed.
    closed = closed_ohlcv_candles(candles, timeframe_ms=60_000)
    if len(closed) < 60:
        return None

    reading = candle_reading(closed[-1])
    sequence = interpret_sequence(closed)
    closes = [float(c[4]) for c in closed]
    recent = closed[-5:]
    prior = closed[-10:-5]
    recent_move = closes[-1] - closes[-6]
    prior_move = closes[-6] - closes[-11]
    if recent_move > 0 and prior_move > 0:
        structure = "movimento recente de alta"
    elif recent_move < 0 and prior_move < 0:
        structure = "movimento recente de baixa"
    else:
        structure = "movimento misto ou lateral"

    # Only completed candles contribute. Group pattern families to avoid duplicate votes.
    detected_patterns = detect_candlestick_patterns(closed)
    advanced_patterns = candlestick_patterns.detect_patterns(closed)
    qualified_advanced_patterns = candlestick_patterns.qualify_directional_patterns(advanced_patterns)
    bullish_patterns = {
        "bullish_engulfing", "bullish_harami", "piercing_line", "tweezer_bottom",
        "morning_star", "three_white_soldiers", "three_inside_up",
        "bullish_marubozu", "lower_wick_rejection", "dragonfly_doji"
    }
    bearish_patterns = {
        "bearish_engulfing", "bearish_harami", "dark_cloud_cover", "tweezer_top",
        "evening_star", "three_black_crows", "three_inside_down",
        "bearish_marubozu", "upper_wick_rejection", "gravestone_doji"
    }
    bull_hits = sorted((set(detected_patterns) & bullish_patterns) | set(qualified_advanced_patterns["bullish"]))
    bear_hits = sorted((set(detected_patterns) & bearish_patterns) | set(qualified_advanced_patterns["bearish"]))
    score = 0
    pattern = sequence["sequence_pattern"]
    if bull_hits and not bear_hits:
        score += 2
    elif bear_hits and not bull_hits:
        score -= 2

    if reading["pattern"] in ("hammer", "inverted_hammer"):
        if "suporte" in sequence["price_zone"] or "mínima recente" in sequence["price_zone"]:
            score += 1
    elif reading["pattern"] in ("shooting_star", "hanging_man"):
        if "resistência" in sequence["price_zone"] or "máxima recente" in sequence["price_zone"]:
            score -= 1

    if "compradores prevalecendo" in sequence["dominance"] or "vantagem recente dos compradores" in sequence["dominance"]:
        score += 1
    elif "vendedores prevalecendo" in sequence["dominance"] or "vantagem recente dos vendedores" in sequence["dominance"]:
        score -= 1

    last_close = float(closed[-1][4])
    indicators = calculate_indicators(closed)
    current_rsi = indicators.get("rsi14")
    bullish_follow_through = last_close > float(closed[-2][4])
    bearish_follow_through = last_close < float(closed[-2][4])
    volume_confirmed = indicators.get("volume_confirmed", False)

    bullish_context = ("compradores prevalecendo" in sequence["dominance"]
                       or "vantagem recente dos compradores" in sequence["dominance"]
                       or "suporte" in sequence["price_zone"])
    bearish_context = ("vendedores prevalecendo" in sequence["dominance"]
                       or "vantagem recente dos vendedores" in sequence["dominance"]
                       or "resistência" in sequence["price_zone"])
    candle_signal = "WAIT"
    if bull_hits and not bear_hits and bullish_context:
        candle_signal = "BUY"
        decision_reason = "Padrão de alta fechado com contexto comprador/suporte: " + ", ".join(bull_hits)
    elif bear_hits and not bull_hits and bearish_context:
        candle_signal = "SELL"
        decision_reason = "Padrão de baixa fechado com contexto vendedor/resistência: " + ", ".join(bear_hits)
    elif bull_hits and bear_hits:
        decision_reason = "WAIT: padrões de alta e baixa conflitantes."
    elif bull_hits or bear_hits:
        decision_reason = "WAIT: padrão detectado sem confirmação de contexto."
    else:
        decision_reason = "WAIT: nenhum padrão direcional confirmado."

    return {
        "close": last_close,
        "candle_time": int(closed[-1][0] / 1000),
        "rsi": current_rsi,
        "pattern": reading["pattern"],
        "detected_patterns": detected_patterns,
        "advanced_patterns": advanced_patterns,
        "qualified_advanced_patterns": qualified_advanced_patterns,
        "bullish_patterns": bull_hits,
        "bearish_patterns": bear_hits,
        "candle_color": reading["color"],
        "candle_meaning": reading["meaning"],
        "candle_shape": {
            "body_ratio": reading["body_ratio"],
            "upper_wick_ratio": reading["upper_wick_ratio"],
            "lower_wick_ratio": reading["lower_wick_ratio"]
        },
        "sequence": sequence,
        "market_structure": structure,
        "bullish_follow_through": bullish_follow_through,
        "bearish_follow_through": bearish_follow_through,
        "volume_confirmed": volume_confirmed,
        "indicators": indicators,
        "score": score,
        "candle_signal": candle_signal,
        "decision_reason": decision_reason,
        "support_zone": round(min(float(c[3]) for c in closed[-20:]), 8),
        "resistance_zone": round(max(float(c[2]) for c in closed[-20:]), 8)
    }

def should_process_closed_candle(state, symbol, candle_time):
    """Return True only once for each newly closed candle per symbol."""
    processed = state.get("last_processed_candles") or {}
    previous = processed.get(symbol)
    if previous is None and symbol == "BTC/USD":
        previous = state.get("last_processed_candle_time", 0)
    return int(candle_time) > int(previous or 0)


def mark_closed_candle_processed(state, symbol, candle_time):
    """Persistable per-symbol cursor; legacy BTC cursor is read-only fallback."""
    processed = state.setdefault("last_processed_candles", {})
    processed[symbol] = int(candle_time)


def load_state():
    try:
        return json.loads(STATE_PATH.read_text())
    except (OSError, json.JSONDecodeError):
        return {"balance": START_BALANCE, "position": {}, "day": "", "daily_pnl": 0.0}

def record_event(event):
    EVENT_PATH.parent.mkdir(parents=True, exist_ok=True)
    event["time"] = datetime.now(timezone.utc).isoformat()
    with EVENT_PATH.open("a") as stream:
        stream.write(json.dumps(event, separators=(",", ":")) + "\n")
    try:
        lines = EVENT_PATH.read_text().splitlines()[-1000:]
        EVENT_PATH.write_text("\n".join(lines) + "\n")
    except OSError:
        pass

def save_state(state):
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2))
    tmp.replace(STATE_PATH)


def fetch_utc_session_ohlcv(exchange, symbol):
    """Fetch the current UTC day's 1m candles for a session-anchored VWAP."""
    now_ms = int(time.time() * 1000)
    start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    since = int(start.timestamp() * 1000)
    rows = []
    seen = set()
    # Binance.US OHLCV requests are paged at 1,000 rows; a UTC day needs at most two pages.
    for _ in range(3):
        batch = exchange.fetch_ohlcv(symbol, timeframe="1m", since=since, limit=1000)
        if not batch:
            break
        for candle in batch:
            timestamp = int(candle[0])
            if timestamp not in seen:
                rows.append(candle)
                seen.add(timestamp)
        last_timestamp = int(batch[-1][0])
        next_since = last_timestamp + 60_000
        if len(batch) < 1000 or next_since <= since or next_since > now_ms:
            break
        since = next_since
    return sorted(rows, key=lambda candle: int(candle[0]))


def attach_btc_1m_pro(analysis, candles, symbol, session_candles):
    """Attach the BTC-only closed-candle strategy; missing VWAP data fails closed."""
    if analysis is None or symbol != "BTC/USD":
        return analysis
    try:
        if not session_candles:
            raise ValueError("dados VWAP da sessão UTC indisponíveis")
        analysis["btc_1m_pro"] = btc_1m_pro.evaluate(
            closed_ohlcv_candles(candles, timeframe_ms=60_000),
            session_candles=closed_ohlcv_candles(session_candles, timeframe_ms=60_000),
            adx_min=BTC_1M_PRO_ADX_MIN,
            volume_factor=BTC_1M_PRO_VOLUME_FACTOR,
        )
    except Exception as exc:
        log.warning("BTC 1M Pro unavailable; blocking BTC entries this cycle: %s", exc)
        analysis["btc_1m_pro"] = {
            "signal": "WAIT",
            "ready": False,
            "confirmed": True,
            "reason": "BTC 1M Pro indisponível; operação bloqueada por segurança: " + type(exc).__name__,
        }
    return analysis


def log_public_egress_ip():
    """Log the public IPv4 seen by external services, without exposing credentials."""
    try:
        with urllib.request.urlopen("https://api.ipify.org", timeout=5) as response:
            ip = response.read(64).decode("ascii", errors="ignore").strip()
        if ip and len(ip) <= 45:
            log.info("Railway public egress IP observed by ipify: %s", ip)
        else:
            log.warning("Could not determine Railway public egress IP.")
    except Exception as exc:
        log.warning("Could not determine Railway public egress IP: %s", type(exc).__name__)



# ---------------- Independent Turtle worker (Spot / long-only) ----------------
TURTLE_STATE_PATH = Path(os.getenv("TURTLE_STATE_PATH", "/data/turtle_state.json"))
TURTLE_DAILY_CACHE = []
TURTLE_DAILY_CACHE_AT = 0.0
TURTLE_CURRENT_DAILY_OPEN = None
TURTLE_FEE_RATE = max(0.0, float(os.getenv("TURTLE_FEE_RATE", "0.001")))


def run_turtle_cycle(exchange):
    """Run only the isolated Turtle engine; never calls legacy indicators/executor."""
    global TURTLE_DAILY_CACHE, TURTLE_DAILY_CACHE_AT, TURTLE_CURRENT_DAILY_OPEN
    symbol = "BTC/USD"
    now = time.time()
    if now - TURTLE_DAILY_CACHE_AT >= 60 or not TURTLE_DAILY_CACHE:
        fetched = exchange.fetch_ohlcv(symbol, timeframe="1d", limit=100)
        now_ms = int(now * 1000)
        # Binance daily candles are UTC-aligned; discard the currently forming day.
        TURTLE_DAILY_CACHE = [
            row for row in fetched
            if int(row[0]) + 86_400_000 <= now_ms
        ]
        forming = [row for row in fetched if int(row[0]) + 86_400_000 > now_ms]
        TURTLE_CURRENT_DAILY_OPEN = float(forming[-1][1]) if forming else None
        TURTLE_DAILY_CACHE_AT = now
    daily = TURTLE_DAILY_CACHE
    ticker = exchange.fetch_ticker(symbol)
    price = float(ticker.get("last") or 0)
    if price <= 0:
        log.warning("TURTLE: invalid BTC/USD ticker; no simulated action.")
        return
    try:
        state = json.loads(TURTLE_STATE_PATH.read_text())
    except FileNotFoundError:
        state = turtle_trading.initial_state(START_BALANCE)
    except json.JSONDecodeError as exc:
        raise RuntimeError("Turtle state is corrupt; refusing to continue.") from exc

    position = state.get("position")
    cash = float(state.get("cash_usd", START_BALANCE))
    equity = cash + (float(position.get("qty") or 0) * price if position else 0.0)
    market = exchange.market(symbol)
    market_rules = turtle_exchange_filters.extract_market_rules(market)
    min_notional = float(market_rules["min_notional"])
    if min_notional <= 0:
        # Missing exchange metadata must not be interpreted as permission to trade.
        min_notional = float("inf")
    tick_size = float(market_rules["tick_size"])
    if tick_size <= 0:
        log.error("TURTLE: Binance.US PRICE_FILTER tickSize unavailable; refusing simulated entry evaluation.")
        return
    next_state, intents = turtle_trading.on_price(
        daily, state, price, equity,
        max_order_usd=MAX_POSITION,
        max_exposure_usd=MAX_TOTAL_EXPOSURE,
        risk_fraction=float(os.getenv("TURTLE_RISK_FRACTION", "0.01")),
        fee_rate=TURTLE_FEE_RATE,
        min_notional_usd=min_notional,
        max_units=4,
        tick_size=tick_size,
        bar_open=TURTLE_CURRENT_DAILY_OPEN,
    )
    next_state["last_daily_candle"] = int(daily[-1][0]) if daily else 0
    TURTLE_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = TURTLE_STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(next_state, indent=2))
    tmp.replace(TURTLE_STATE_PATH)
    for intent in intents:
        log.info("TURTLE PAPER %s", json.dumps(intent, sort_keys=True))
        record_event({
            "type": "turtle_" + str(intent.get("action", "event")).lower(),
            "strategy": "TURTLE",
            "symbol": symbol,
            "price": price,
            "intent": intent,
            "equity_usd": equity,
            "message": "Turtle isolado (paper): " + str(intent.get("action", "WAIT")),
        })



def main():
    exchange_config = {
        "enableRateLimit": True,
        "timeout": 15000,
        "options": {"defaultType": "spot", "fetchCurrencies": False},
    }
    if LIVE_TRADING or VALIDATE_PRIVATE_API:
        # Binance.US system-generated Exchange API keys are 64 characters.
        # Strip accidental whitespace/newlines but never log the credential itself.
        api_key = os.getenv("BINANCE_API_KEY", "").strip()
        api_secret = os.getenv("BINANCE_API_SECRET", "").strip()
        if not api_key or not api_secret:
            raise RuntimeError("Private Binance.US credentials are missing. Set a system-generated Exchange API key and its secret in Railway.")
        if len(api_key) != 64:
            raise RuntimeError(
                "Binance.US API key has an invalid length after trimming "
                f"(got {len(api_key)} characters; expected 64 for a system-generated Exchange API key). "
                "Create a new system-generated key in Binance.US API Management and update Railway. "
                "Never paste the key into chat or logs."
            )
        exchange_config.update({"apiKey": api_key, "secret": api_secret})
    exchange = ccxt.binanceus(exchange_config)
    if LIVE_TRADING:
        log_public_egress_ip()
    exchange.load_markets()
    if LIVE_TRADING or VALIDATE_PRIVATE_API:
        live_execution.validate_private_connection(exchange)
    if LIVE_TRADING:
        # The user explicitly authorized one initial conversion of up to USD 5
        # in existing BTC to seed the bot's USD balance. This is one-time and
        # protected by durable pending/completed state in live_execution.py.
        live_execution.ensure_bootstrap_funds(exchange)
        # New explicit user authorization: use remaining BTC as BTC/USD trading capital.
        # Conversion is capped at USD 25 total and USD 5 per individual order.
        live_execution.ensure_authorized_btc_funding(exchange)
    global LIVE_TRADE_PERMISSION_OK, LIVE_TRADE_PERMISSION_ERROR
    LIVE_TRADE_PERMISSION_OK = not LIVE_TRADING
    LIVE_TRADE_PERMISSION_ERROR = None
    if LIVE_TRADING:
        live_execution.recover_known_auth_rejection()
    if LIVE_TRADING or VALIDATE_PRIVATE_API:
        try:
            permission_ok = bool(live_execution.validate_trade_permission(exchange))
            if LIVE_TRADING:
                LIVE_TRADE_PERMISSION_OK = permission_ok
                if not permission_ok:
                    LIVE_TRADE_PERMISSION_ERROR = "Binance.US não conseguiu validar a permissão Spot Trading."
            elif permission_ok:
                log.info("Binance.US Spot Trading permission validated with a NON-EXECUTING test order; PAPER mode remains active.")
        except Exception as exc:
            if LIVE_TRADING:
                LIVE_TRADE_PERMISSION_OK = False
                LIVE_TRADE_PERMISSION_ERROR = "{}: {}".format(type(exc).__name__, exc)
                log.error(
                    "LIVE TRADING BLOCKED by Binance.US authorization; analysis will continue, "
                    "but no real orders will be sent until permission check passes: %s",
                    LIVE_TRADE_PERMISSION_ERROR
                )
            else:
                log.error("Non-executing Spot Trading permission test failed in validation-only mode; PAPER remains active: %s", exc)
    next_trade_permission_check = time.monotonic() + 300
    log.info("Binance.US market connection ready; mode=%s",
             "LIVE TRADING" if LIVE_TRADING else ("PRIVATE API VALIDATED ONLY" if VALIDATE_PRIVATE_API else "PAPER ONLY"))

    state = load_state()
    log.info("CryptoBot worker started | exchange=Binance.US | mode=%s | symbols=%s | timeframes=%s",
             "LIVE" if LIVE_TRADING else "PAPER", SYMBOLS, TIMEFRAMES)
    global WORKER_HEARTBEAT_AT, WORKER_STARTED_AT
    WORKER_STARTED_AT = datetime.now(timezone.utc).isoformat()
    while running:
        WORKER_HEARTBEAT_AT = datetime.now(timezone.utc).isoformat()
        # Pace every scan, including early-continue paths, to avoid tight API polling.
        time.sleep(SCAN_SECONDS)
        if LIVE_TRADING and not LIVE_TRADE_PERMISSION_OK and time.monotonic() >= next_trade_permission_check:
            next_trade_permission_check = time.monotonic() + 300
            try:
                LIVE_TRADE_PERMISSION_OK = bool(live_execution.validate_trade_permission(exchange))
                LIVE_TRADE_PERMISSION_ERROR = None if LIVE_TRADE_PERMISSION_OK else (
                    "Saldo BTC livre abaixo do mínimo da Binance.US para validar uma ordem."
                )
                if LIVE_TRADE_PERMISSION_OK:
                    log.info("LIVE trading authorization is now valid; real-order path is unlocked.")
            except Exception as exc:
                LIVE_TRADE_PERMISSION_OK = False
                LIVE_TRADE_PERMISSION_ERROR = "{}: {}".format(type(exc).__name__, exc)
                log.error("LIVE trading authorization still blocked: %s", LIVE_TRADE_PERMISSION_ERROR)
        if STRATEGY_MODE == "turtle":
            try:
                run_turtle_cycle(exchange)
            except Exception:
                log.exception("TURTLE cycle failed; worker remains active and no legacy strategy is invoked.")
            continue
        today = datetime.now(timezone.utc).date().isoformat()
        if state.get("day") != today:
            state["day"], state["daily_pnl"] = today, 0.0
        for symbol in SYMBOLS:
            if symbol not in exchange.markets:
                log.warning("Skipping unsupported market: %s", symbol)
                continue
            # Check an open live position against the current ticker on every poll,
            # not only when a new 1m candle closes. This keeps the 2% net target
            # and ATR protection independent of the strategy's candle signal.
            if LIVE_TRADING and LIVE_TRADE_PERMISSION_OK:
                try:
                    live_execution.monitor_position(exchange, symbol)
                except Exception:
                    log.exception("LIVE position monitor failed; worker remains active.")
            try:
                candles = exchange.fetch_ohlcv(symbol, timeframe="1m", limit=1000)
                one_minute = analyze(candles)
            except Exception as exc:
                log.warning("%s 1m data error: %s", symbol, exc)
                continue
            if not one_minute:
                log.warning("%s 1m feed returned insufficient closed candles.", symbol)
                continue

            # Analyze each newly closed 1m candle once. The forming candle is excluded by analyze().
            candle_time = int(one_minute["candle_time"])
            processed_candles = state.get("last_processed_candles") or {}
            last_processed = int(processed_candles.get(symbol) or (
                state.get("last_processed_candle_time", 0) if symbol == "BTC/USD" else 0
            ) or 0)
            if not should_process_closed_candle(state, symbol, candle_time):
                continue
            if last_processed and candle_time > last_processed + 60:
                missed = max(0, (candle_time - last_processed) // 60 - 1)
                log.warning("%s 1m feed gap: %s closed candle(s) elapsed; evaluating newest closed candle only.",
                            symbol, missed)

            results = {"1m": one_minute}
            if symbol == "BTC/USD":
                try:
                    session_candles = fetch_utc_session_ohlcv(exchange, symbol)
                    attach_btc_1m_pro(one_minute, candles, symbol, session_candles)
                except Exception as exc:
                    log.warning("BTC 1m Pro session data unavailable: %s", type(exc).__name__)
            total = one_minute["score"]
            decision = multi_timeframe_decision(results, require_1m_confirmation=True)
            votes = decision["votes"]
            signal_name = decision["signal"]
            price = one_minute["close"]
            decision_reason = decision["reason"]
            candle_lag = max(0.0, time.time() - (candle_time + 60))  # candle_time is the candle OPEN, not its close
            log.info("%s signal=%s timeframe=1m candle_time=%s candle_lag_seconds=%.1f score=%s price=%.8f votes=%s reason=%s",
                     symbol, signal_name, candle_time, candle_lag, total, price,
                     json.dumps(votes), decision_reason)
            record_event({"type": "analysis", "symbol": symbol, "signal": signal_name,
                          "score": total, "price": price, "timeframes": results,
                          "votes": votes, "decision_reason": decision_reason,
                          "signal_candle_time": one_minute.get("candle_time") if one_minute else None,
                          "pattern": one_minute.get("pattern") if one_minute else None,
                          "detected_patterns": one_minute.get("detected_patterns", []) if one_minute else [],
                          "advanced_patterns": one_minute.get("advanced_patterns", []) if one_minute else [],
                          "qualified_advanced_patterns": one_minute.get("qualified_advanced_patterns", {}) if one_minute else {},
                          "btc_1m_pro": one_minute.get("btc_1m_pro", {}) if one_minute else {},
                          "bullish_patterns": one_minute.get("bullish_patterns", []) if one_minute else [],
                          "bearish_patterns": one_minute.get("bearish_patterns", []) if one_minute else [],
                          "candle_color": one_minute.get("candle_color") if one_minute else None,
                          "candle_shape": one_minute.get("candle_shape") if one_minute else {},
                          "sequence": one_minute.get("sequence") if one_minute else {},
                          "market_structure": one_minute.get("market_structure") if one_minute else {},
                          "support_zone": one_minute.get("support_zone") if one_minute else None,
                          "resistance_zone": one_minute.get("resistance_zone") if one_minute else None,
                          "message": "Análise por candles: " + signal_name + " — " + decision_reason})
            if LIVE_TRADING:
                if LIVE_TRADE_PERMISSION_OK:
                    try:
                        live_execution.process_signal(exchange, symbol, signal_name, price, atr=(results.get("1m") or {}).get("indicators", {}).get("atr14"))
                    except Exception as exc:
                        error_text = str(exc)
                        if "-2015" in error_text and "Invalid API-key, IP, or permissions for action" in error_text:
                            LIVE_TRADE_PERMISSION_OK = False
                            LIVE_TRADE_PERMISSION_ERROR = "Binance.US recusou a permissão TRADE (-2015); confira Spot Trading e a lista de IPs."
                            next_trade_permission_check = time.monotonic() + 300
                            log.error("LIVE trading authorization revoked by Binance.US (-2015). Worker remains active; no further real orders until the non-executing permission test passes.")
                        else:
                            log.exception("LIVE order attempt failed; worker remains active. Any ambiguous pending order is retained for reconciliation.")
                else:
                    log.warning(
                        "LIVE BLOCK: signal=%s for %s; Binance.US Spot Trading authorization is not valid. "
                        "No order sent. Worker remains active and will recheck authorization.",
                        signal_name, symbol
                    )
                mark_closed_candle_processed(state, symbol, candle_time)
                save_state(state)
                continue
            # Paper-only bookkeeping.
            pos = state["position"].get(symbol)
            if state["daily_pnl"] <= -DAILY_LOSS_LIMIT:
                log.warning("Daily paper loss limit reached; no simulated entries today.")
                mark_closed_candle_processed(state, symbol, candle_time)
                save_state(state)
                continue
            current_exposure = sum(float(p.get("cost", 0)) for p in state.get("position", {}).values())
            if (signal_name == "BUY" and not pos and state["balance"] >= MAX_POSITION
                    and current_exposure + MAX_POSITION <= MAX_TOTAL_EXPOSURE):
                qty = MAX_POSITION / price
                state["balance"] -= MAX_POSITION
                state["position"][symbol] = {"qty": qty, "entry": price, "cost": MAX_POSITION,
                                                   "entry_patterns": one_minute.get("detected_patterns", []) if one_minute else [],
                                                   "entry_reason": decision_reason}
                log.info("PAPER BUY %s qty=%.8f entry=%.8f cost=$%.2f", symbol, qty, price, MAX_POSITION)
                record_event({"type": "paper_buy", "symbol": symbol, "price": price,
                              "qty": qty, "amount": MAX_POSITION,
                              "entry_patterns": one_minute.get("detected_patterns", []) if one_minute else [],
                              "entry_reason": decision_reason,
                              "signal_candle_time": one_minute.get("candle_time") if one_minute else None,
                              "message": "Compra simulada de " + symbol})
            elif signal_name == "SELL" and pos:
                proceeds = pos["qty"] * price
                pnl = proceeds - pos["cost"]
                state["balance"] += proceeds
                state["daily_pnl"] += pnl
                del state["position"][symbol]
                log.info("PAPER SELL %s proceeds=$%.2f pnl=$%.2f", symbol, proceeds, pnl)
                record_event({"type": "paper_sell", "symbol": symbol, "price": price,
                              "qty": pos["qty"], "amount": proceeds, "pnl": pnl,
                              "exit_patterns": one_minute.get("detected_patterns", []) if one_minute else [],
                              "entry_patterns": pos.get("entry_patterns", []),
                              "entry_reason": pos.get("entry_reason", ""),
                              "message": "Venda simulada de " + symbol})
            mark_closed_candle_processed(state, symbol, candle_time)
            save_state(state)

if __name__ == "__main__":
    try:
        main()
    except Exception:
        log.exception("Worker stopped by an unhandled error")
        raise
