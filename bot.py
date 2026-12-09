import json
import logging
import os
import signal
import time
from datetime import datetime, timezone
from pathlib import Path

import ccxt

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("cryptobot")

# This worker is intentionally PAPER-ONLY. It never submits exchange orders.
if os.getenv("LIVE_TRADING", "false").lower() == "true":
    raise RuntimeError("Safety lock: LIVE_TRADING=true is unsupported by this paper worker.")
if os.getenv("PAPER_TRADING", "true").lower() != "true":
    raise RuntimeError("Set PAPER_TRADING=true. This build only supports simulation.")

SYMBOLS = [s.strip() for s in os.getenv("SYMBOLS", "BTC/USD,ETH/USD").split(",") if s.strip()]
TIMEFRAMES = ("1m", "5m", "15m", "1h", "4h")
SCAN_SECONDS = max(30, int(os.getenv("SCAN_INTERVAL_SECONDS", "60")))
MAX_POSITION = max(1.0, float(os.getenv("MAX_POSITION_USD", "5")))
START_BALANCE = max(1.0, float(os.getenv("PAPER_BALANCE_USD", "25")))
DAILY_LOSS_LIMIT = max(0.0, float(os.getenv("DAILY_LOSS_LIMIT_USD", "1")))
STATE_PATH = Path(os.getenv("STATE_PATH", "/data/state.json"))
EVENT_PATH = Path(os.getenv("EVENT_PATH", "/data/events.jsonl"))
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

def candle_pattern(c):
    o, h, low, close = c[1], c[2], c[3], c[4]
    body = abs(close - o)
    span = max(h - low, 1e-12)
    upper, lower = h - max(o, close), min(o, close) - low
    if body / span < 0.1:
        return "doji"
    if lower > body * 2 and upper < body:
        return "hammer"
    if upper > body * 2 and lower < body:
        return "shooting_star"
    return "bullish" if close > o else "bearish"

def analyze(candles):
    # Ignore the currently forming candle.
    closed = candles[:-1]
    if len(closed) < 60:
        return None
    closes = [float(c[4]) for c in closed]
    volumes = [float(c[5]) for c in closed]
    fast, slow = ema(closes[-60:], 9), ema(closes[-60:], 21)
    strength = rsi(closes)
    pattern = candle_pattern(closed[-1])
    avg_volume = sum(volumes[-21:-1]) / 20
    volume_ok = volumes[-1] > avg_volume
    score = 0
    if fast and slow and fast > slow: score += 1
    if fast and slow and fast < slow: score -= 1
    if strength is not None and 50 < strength < 70: score += 1
    if strength is not None and 30 < strength < 50: score -= 1
    if pattern in ("hammer", "bullish"): score += 1
    if pattern in ("shooting_star", "bearish"): score -= 1
    if volume_ok and score > 0: score += 1
    if volume_ok and score < 0: score -= 1
    return {"close": closes[-1], "ema9": fast, "ema21": slow, "rsi": strength,
            "pattern": pattern, "volume_confirmed": volume_ok, "score": score}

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

def main():
    # This worker is paper-only and needs public market data only.
    # Do not load or test private API credentials; no account access or orders are used.
    exchange = ccxt.binanceus({
        "enableRateLimit": True,
        "options": {"defaultType": "spot", "fetchCurrencies": False},
    })
    exchange.load_markets()
    log.info("Binance.US public market-data connection ready; private API disabled (paper-only).")

    state = load_state()
    log.info("CryptoBot paper worker started | exchange=Binance.US | symbols=%s | timeframes=%s | virtual_balance=$%.2f | live_orders=DISABLED",
             SYMBOLS, TIMEFRAMES, state["balance"])
    while running:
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
            total = sum(v["score"] for v in usable)
            signal_name = "BUY" if total >= 4 else "SELL" if total <= -4 else "WAIT"
            price = usable[0]["close"]
            log.info("%s signal=%s multi_tf_score=%s price=%.8f analyses=%s",
                     symbol, signal_name, total, price,
                     json.dumps(results, separators=(",", ":")))
            record_event({"type": "analysis", "symbol": symbol, "signal": signal_name,
                          "score": total, "price": price, "timeframes": results,
                          "message": "Análise concluída: " + signal_name + " score " + str(total)})
            # Paper-only bookkeeping. No live order functions are present.
            pos = state["position"].get(symbol)
            if state["daily_pnl"] <= -DAILY_LOSS_LIMIT:
                log.warning("Daily paper loss limit reached; no simulated entries today.")
                continue
            if signal_name == "BUY" and not pos and state["balance"] >= MAX_POSITION:
                qty = MAX_POSITION / price
                state["balance"] -= MAX_POSITION
                state["position"][symbol] = {"qty": qty, "entry": price, "cost": MAX_POSITION}
                log.info("PAPER BUY %s qty=%.8f entry=%.8f cost=$%.2f", symbol, qty, price, MAX_POSITION)
                record_event({"type": "paper_buy", "symbol": symbol, "price": price,
                              "qty": qty, "amount": MAX_POSITION,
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
                              "message": "Venda simulada de " + symbol})
        save_state(state)
        time.sleep(SCAN_SECONDS)

if __name__ == "__main__":
    try:
        main()
    except Exception:
        log.exception("Worker stopped by an unhandled error")
        raise
