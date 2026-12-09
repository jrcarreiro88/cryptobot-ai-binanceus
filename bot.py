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

LIVE_TRADING = os.getenv("LIVE_TRADING", "false").lower() == "true"
VALIDATE_PRIVATE_API = os.getenv("VALIDATE_PRIVATE_API", "false").lower() == "true"
if LIVE_TRADING and os.getenv("PAPER_TRADING", "false").lower() == "true":
    raise RuntimeError("Set PAPER_TRADING=false when LIVE_TRADING=true.")
if not LIVE_TRADING and os.getenv("PAPER_TRADING", "true").lower() != "true":
    raise RuntimeError("Paper mode requires PAPER_TRADING=true.")

SYMBOLS = [s.strip() for s in os.getenv("SYMBOLS", "BTC/USD,ETH/USD").split(",") if s.strip()]
TIMEFRAMES = ("1m", "5m", "15m", "1h", "4h")
SCAN_SECONDS = max(30, int(os.getenv("SCAN_INTERVAL_SECONDS", "60")))
MAX_POSITION = max(1.0, float(os.getenv("MAX_POSITION_USD", "5")))
MAX_TOTAL_EXPOSURE = max(MAX_POSITION, float(os.getenv("MAX_TOTAL_EXPOSURE_USD", "25")))
START_BALANCE = max(1.0, float(os.getenv("PAPER_BALANCE_USD", "25")))
DAILY_LOSS_LIMIT = max(0.0, float(os.getenv("DAILY_LOSS_LIMIT_USD", "10")))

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
    bull_hits = sorted(set(detected_patterns) & bullish_patterns)
    bear_hits = sorted(set(detected_patterns) & bearish_patterns)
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

    # Candle-only strategy: EMA crossover is not calculated or used.
    last_close = float(closed[-1][4])
    # TradingView ta.rsi uses Wilder's RMA smoothing.
    changes = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
    gains = [max(change, 0.0) for change in changes]
    losses = [max(-change, 0.0) for change in changes]
    avg_gain = sum(gains[:7]) / 7
    avg_loss = sum(losses[:7]) / 7
    rsi_series = [None] * 7
    rsi_series.append(100.0 if avg_loss == 0 else 100 - 100 / (1 + avg_gain / avg_loss))
    for i in range(7, len(gains)):
        avg_gain = (avg_gain * 6 + gains[i]) / 7
        avg_loss = (avg_loss * 6 + losses[i]) / 7
        rsi_series.append(100.0 if avg_loss == 0 else 100 - 100 / (1 + avg_gain / avg_loss))
    current_rsi = rsi_series[-1]
    bullish_follow_through = last_close > float(closed[-2][4])
    bearish_follow_through = last_close < float(closed[-2][4])

    # Candle-price-action strategy: completed formations and market location decide signals.
    bullish_context = ("compradores prevalecendo" in sequence["dominance"]
                       or "vantagem recente dos compradores" in sequence["dominance"]
                       or "suporte" in sequence["price_zone"])
    bearish_context = ("vendedores prevalecendo" in sequence["dominance"]
                       or "vantagem recente dos vendedores" in sequence["dominance"]
                       or "resistência" in sequence["price_zone"])
    candle_signal = "WAIT"
    if bull_hits and not bear_hits and bullish_context:
        candle_signal = "BUY"
        decision_reason = "Padrão de alta confirmado no fechamento, sem padrão contrário e com contexto comprador/suporte: " + ", ".join(bull_hits)
    elif bear_hits and not bull_hits and bearish_context:
        candle_signal = "SELL"
        decision_reason = "Padrão de baixa confirmado no fechamento, sem padrão contrário e com contexto vendedor/resistência: " + ", ".join(bear_hits)
    elif bull_hits and bear_hits:
        decision_reason = "WAIT: padrões de alta e baixa conflitantes no candle fechado."
    elif bull_hits or bear_hits:
        decision_reason = "WAIT: padrão detectado, mas sem confirmação suficiente pela estrutura/preço."
    else:
        decision_reason = "WAIT: nenhum padrão direcional de candle confirmado."

    return {
        "close": last_close,
        "candle_time": int(closed[-1][0] / 1000),
        "rsi": current_rsi,
        "pattern": reading["pattern"],
        "detected_patterns": detected_patterns,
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
        "volume_confirmed": None,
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
                    candles = exchange.fetch_ohlcv(symbol, timeframe=timeframe, limit=100)
                    results[timeframe] = analyze(candles)
                except Exception as exc:
                    log.warning("%s %s data error: %s", symbol, timeframe, exc)
            usable = [v for v in results.values() if v]
            if not usable:
                continue
            # The requested Pine strategy is specifically M1; other timeframes remain context only.
            total = sum(v["score"] for v in usable)
            votes = {side: [tf for tf, v in results.items() if v and v["candle_signal"] == side]
                     for side in ("BUY", "SELL")}
            one_minute = results.get("1m")
            signal_name = one_minute["candle_signal"] if one_minute else "WAIT"
            price = one_minute["close"] if one_minute else usable[0]["close"]
            decision_reason = ("M1 — " + one_minute["decision_reason"] if one_minute
                               else "Aguardando dados suficientes do gráfico M1.")
            log.info("%s signal=%s multi_tf_score=%s price=%.8f votes=%s",
                     symbol, signal_name, total, price, json.dumps(votes))
            record_event({"type": "analysis", "symbol": symbol, "signal": signal_name,
                          "score": total, "price": price, "timeframes": results,
                          "votes": votes, "decision_reason": decision_reason,
                          "signal_candle_time": one_minute.get("candle_time") if one_minute else None,
                          "pattern": one_minute.get("pattern") if one_minute else None,
                          "detected_patterns": one_minute.get("detected_patterns", []) if one_minute else [],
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
                        live_execution.process_signal(exchange, symbol, signal_name, price)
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
