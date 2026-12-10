import json
import logging
import os
import signal
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import ccxt

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("cryptobot")

import live_execution
import candlestick_patterns
import btc_1m_pro
from market_data import diagnose_ohlcv

LIVE_TRADING = os.getenv("LIVE_TRADING", "false").lower() == "true"
VALIDATE_PRIVATE_API = os.getenv("VALIDATE_PRIVATE_API", "false").lower() == "true"
if LIVE_TRADING and os.getenv("PAPER_TRADING", "false").lower() == "true":
    raise RuntimeError("Set PAPER_TRADING=false when LIVE_TRADING=true.")
if not LIVE_TRADING and os.getenv("PAPER_TRADING", "true").lower() != "true":
    raise RuntimeError("Paper mode requires PAPER_TRADING=true.")

SYMBOLS = [s.strip() for s in os.getenv("SYMBOLS", "BTC/USD,ETH/USD").split(",") if s.strip()]
TIMEFRAMES = ("1m", "5m", "15m", "1h", "4h")
SCAN_SECONDS = max(30, int(os.getenv("SCAN_INTERVAL_SECONDS", "60")))
MAX_POSITION = max(1.0, float(os.getenv("MAX_POSITION_USD", "10")))
MAX_TOTAL_EXPOSURE = max(MAX_POSITION, float(os.getenv("MAX_TOTAL_EXPOSURE_USD", "25")))
START_BALANCE = max(1.0, float(os.getenv("PAPER_BALANCE_USD", "25")))
DAILY_LOSS_LIMIT = max(0.0, float(os.getenv("DAILY_LOSS_LIMIT_USD", "10")))
BTC_1M_PRO_ADX_MIN = max(0.0, float(os.getenv("BTC_1M_PRO_ADX_MIN", "18")))
BTC_1M_PRO_VOLUME_FACTOR = max(0.1, float(os.getenv("BTC_1M_PRO_VOLUME_FACTOR", "1.05")))

STATE_PATH = Path(os.getenv("STATE_PATH", "/data/state.json"))
EVENT_PATH = Path(os.getenv("EVENT_PATH", "/data/events.jsonl"))
LIVE_TRADE_PERMISSION_OK = False
LIVE_TRADE_PERMISSION_ERROR = None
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

    macd_line = signal_line = macd_hist = None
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

    bb_mid = sum(closes[-20:]) / 20.0 if len(closes) >= 20 else None
    bb_upper = bb_lower = None
    if bb_mid is not None:
        variance = sum((x - bb_mid) ** 2 for x in closes[-20:]) / 20.0
        deviation = variance ** 0.5
        bb_upper, bb_lower = bb_mid + 2 * deviation, bb_mid - 2 * deviation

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
    return {
        "ema9": ema9[-1] if ema9 else None, "ema20": ema20[-1] if ema20 else None,
        "ema21": ema21[-1] if ema21 else None, "ema50": ema50[-1] if ema50 else None,
        "trend": trend, "rsi14": rsi_value, "macd": macd_line,
        "macd_signal": signal_line, "macd_histogram": macd_hist,
        "atr14": atr_value, "adx14": adx_value, "volume_sma20": volume_avg,
        "volume_ratio": volume_ratio, "volume_confirmed": bool(volume_ratio is not None and volume_ratio >= 1.15),
        "vwap20": vwap_value, "bollinger_mid": bb_mid,
        "bollinger_upper": bb_upper, "bollinger_lower": bb_lower,
        "close_above_vwap": bool(vwap_value is not None and last > vwap_value),
    }


def multi_timeframe_decision(results, require_1m_confirmation=False):
    """BTC 1m is the primary trigger; 4h/1h trend and 15m momentum remain context filters."""
    required = ("4h", "1h", "15m", "5m")
    missing = [tf for tf in required if not results.get(tf)]
    if missing:
        return {"signal": "WAIT", "reason": "WAIT: dados insuficientes em " + ", ".join(missing),
                "votes": {}, "trend": "unknown"}
    frames = {tf: results[tf] for tf in required}
    indicators = {tf: frames[tf].get("indicators", {}) for tf in required}
    trends = {tf: indicators[tf].get("trend", "neutral") for tf in ("4h", "1h")}
    one_hour = indicators["1h"]
    fifteen = indicators["15m"]
    volume_ok = any((results.get(tf) or {}).get("indicators", {}).get("volume_confirmed") for tf in ("1m", "5m", "15m"))
    atr_value = one_hour.get("atr14")
    atr_ok = atr_value is not None and float(atr_value or 0) > 0

    # Spot-only system: BUY opens BTC; SELL only exits bot-owned BTC.
    # BTC 1m Pro is the primary trigger; 4h/1h regime and 15m momentum
    # remain context filters, while 5m/15m opposing candles block entries.
    btc_1m_pro = (results.get("1m") or {}).get("btc_1m_pro")
    one_minute_buy_ok = (not require_1m_confirmation or
                         (btc_1m_pro is not None and btc_1m_pro.get("signal") == "BUY"))
    one_minute_sell_ok = (not require_1m_confirmation or
                          (btc_1m_pro is not None and btc_1m_pro.get("signal") == "SELL"))
    buy_regime = trends["1h"] == "bullish" and trends["4h"] != "bearish"
    sell_regime = trends["1h"] == "bearish" and trends["4h"] != "bullish"
    buy_momentum = (
        indicators["15m"].get("macd_histogram") is not None
        and indicators["15m"]["macd_histogram"] > 0
        and 42 <= float(indicators["15m"].get("rsi14") or 0) <= 78
    )
    sell_momentum = (
        indicators["15m"].get("macd_histogram") is not None
        and indicators["15m"]["macd_histogram"] < 0
        and 22 <= float(indicators["15m"].get("rsi14") or 100) <= 58
    )
    bullish_setup = ((not require_1m_confirmation or (btc_1m_pro is not None and btc_1m_pro.get("signal") == "BUY"))
                     and frames["5m"]["candle_signal"] != "SELL"
                     and frames["15m"]["candle_signal"] != "SELL")
    bearish_setup = ((not require_1m_confirmation or (btc_1m_pro is not None and btc_1m_pro.get("signal") == "SELL"))
                     and frames["5m"]["candle_signal"] != "BUY"
                     and frames["15m"]["candle_signal"] != "BUY")

    if buy_regime and bullish_setup and buy_momentum and volume_ok and atr_ok and one_minute_buy_ok:
        signal, trend = "BUY", "bullish"
        reason = ("BUY: BTC 1m Pro confirmado, tendência 1h alinhada com 4h, momentum 15m, "
                  "volume e ATR disponíveis; stop móvel por ATR ativo.")
    elif sell_regime and bearish_setup and sell_momentum and volume_ok and atr_ok and one_minute_sell_ok:
        signal, trend = "SELL", "bearish"
        reason = ("SELL: BTC 1m Pro confirmado, tendência 1h alinhada com 4h, momentum 15m, "
                  "volume e ATR disponíveis.")
    else:
        signal, trend = "WAIT", "mixed"
        blockers = []
        if not buy_regime and not sell_regime:
            blockers.append("regime 4h/1h sem direção alinhada")
        if not bullish_setup and not bearish_setup:
            blockers.append("gatilho 5m ou confirmação 15m em conflito")
        if require_1m_confirmation and btc_1m_pro is not None:
            if buy_regime and buy_momentum and volume_ok and atr_ok and not one_minute_buy_ok:
                blockers.append("BTC 1m Pro não confirmou BUY")
            elif sell_regime and sell_momentum and volume_ok and atr_ok and not one_minute_sell_ok:
                blockers.append("BTC 1m Pro não confirmou SELL")
        if not buy_momentum and not sell_momentum:
            blockers.append("momentum MACD/RSI 15m não confirmado")
        if not volume_ok:
            blockers.append("volume não confirmado em 1m, 5m nem 15m")
        if not atr_ok:
            blockers.append("ATR 1h indisponível; entrada bloqueada sem proteção")
        if require_1m_confirmation:
            if btc_1m_pro is None:
                blockers.append("BTC 1m Pro indisponível; confirmação de 1m obrigatória")
            elif buy_regime and bullish_setup and buy_momentum and volume_ok and atr_ok and not one_minute_buy_ok:
                blockers.append("BTC 1m Pro não confirmou BUY")
            elif sell_regime and bearish_setup and sell_momentum and volume_ok and atr_ok and not one_minute_sell_ok:
                blockers.append("BTC 1m Pro não confirmou SELL")
        reason = "WAIT: " + ("; ".join(blockers) if blockers else "confirmações incompletas.")

    btc_pro = btc_1m_pro
    decision = {
        "signal": signal,
        "reason": reason,
        "votes": {side: [tf for tf in required if frames[tf]["candle_signal"] == side]
                  for side in ("BUY", "SELL")},
        "trend": trend,
        "timeframe_trends": trends,
        "volume_confirmed": volume_ok,
        "atr_1h": atr_value,
        "one_minute_confirmation_required": require_1m_confirmation,
        "one_minute_confirmed": (
            (signal == "BUY" and one_minute_buy_ok)
            or (signal == "SELL" and one_minute_sell_ok)
        ),
    }
    if btc_pro is not None:
        decision["btc_1m_pro"] = btc_pro
    return decision



def analyze(candles):
    # Candle-only price action: ignore the currently forming candle.
    closed = candles[:-1]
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
            candles[:-1],
            session_candles=session_candles,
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


def main():
    exchange_config = {
        "enableRateLimit": True,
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
    while running:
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
        today = datetime.now(timezone.utc).date().isoformat()
        if state.get("day") != today:
            state["day"], state["daily_pnl"] = today, 0.0
        for symbol in SYMBOLS:
            if symbol not in exchange.markets:
                log.warning("Skipping unsupported market: %s", symbol)
                continue
            results = {}
            for timeframe in TIMEFRAMES:
                try:
                    candles = exchange.fetch_ohlcv(
                        symbol, timeframe=timeframe, limit=1000 if timeframe == "1m" else 100
                    )
                    feed = diagnose_ohlcv(candles, timeframe)
                    if symbol == "BTC/USD":
                        log.info(
                            "OHLCV Binance.US %s market_id=%s timeframe=%s bars=%s "
                            "zero_volume_last100=%s nonzero_volume_last100=%s "
                            "gaps_last100=%s latest_age_sec=%.1f valid=%s",
                            symbol, exchange.market(symbol).get("id"), timeframe,
                            feed["bars"], feed["zero_volume_bars"],
                            feed["nonzero_volume_bars"], feed["missing_intervals"],
                            feed["latest_age_seconds"], feed["valid"]
                        )
                    if not feed["valid"]:
                        log.warning(
                            "Rejecting invalid/stale OHLCV for %s %s: %s",
                            symbol, timeframe, feed["problems"]
                        )
                        continue
                    analysis = analyze(candles)
                    if timeframe == "1m" and symbol == "BTC/USD" and analysis:
                        session_candles = fetch_utc_session_ohlcv(exchange, symbol)
                        attach_btc_1m_pro(analysis, candles, symbol, session_candles)
                    results[timeframe] = analysis
                except Exception as exc:
                    log.warning("%s %s data error: %s", symbol, timeframe, exc)
            usable = [v for v in results.values() if v]
            if not usable:
                continue
            total = sum(v["score"] for v in usable)
            one_minute = results.get("1m")
            decision = multi_timeframe_decision(results, require_1m_confirmation=(symbol == "BTC/USD"))
            votes = decision["votes"]
            signal_name = decision["signal"]
            price = one_minute["close"] if one_minute else usable[0]["close"]
            decision_reason = decision["reason"]
            log.info("%s signal=%s multi_tf_score=%s price=%.8f votes=%s reason=%s",
                     symbol, signal_name, total, price, json.dumps(votes), decision_reason)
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
                        live_execution.process_signal(exchange, symbol, signal_name, price, atr=(results.get("1h") or {}).get("indicators", {}).get("atr14"))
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
                continue
            # Paper-only bookkeeping.
            pos = state["position"].get(symbol)
            if state["daily_pnl"] <= -DAILY_LOSS_LIMIT:
                log.warning("Daily paper loss limit reached; no simulated entries today.")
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
        save_state(state)
        time.sleep(SCAN_SECONDS)

if __name__ == "__main__":
    try:
        main()
    except Exception:
        log.exception("Worker stopped by an unhandled error")
        raise
