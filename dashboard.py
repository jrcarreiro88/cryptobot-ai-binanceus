import json
import logging
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import ccxt
from flask import Flask, jsonify, send_from_directory
import bot

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("cryptobot-dashboard")
app = Flask(__name__)
EVENT_PATH = Path(os.getenv("EVENT_PATH", "/data/events.jsonl"))
DATA = {"updated_at": None, "prices": {}, "signals": {}, "history": [], "candles": {}}
LOCK = threading.Lock()
SYMBOLS = bot.SYMBOLS

@app.get("/")
def home():
    return send_from_directory(".", "dashboard.html")

@app.get("/api/state")
def state():
    try:
        paper = bot.load_state()
    except Exception:
        paper = {"balance": bot.START_BALANCE, "position": {}, "daily_pnl": 0}
    with LOCK:
        market = json.loads(json.dumps(DATA))
    positions = paper.get("position", {})
    market["paper"] = {
        "balance": paper.get("balance", bot.START_BALANCE),
        "daily_pnl": paper.get("daily_pnl", 0),
        "positions": positions,
        "starting_balance": bot.START_BALANCE,
    }
    market["mode"] = "PAPER ONLY"
    market["exchange"] = "Binance.US"
    try:
        lines = EVENT_PATH.read_text().splitlines()[-120:]
        market["events"] = [json.loads(line) for line in lines if line.strip()]
    except (OSError, json.JSONDecodeError):
        market["events"] = []
    market["worker"] = {"running": True, "scan_seconds": bot.SCAN_SECONDS,
                        "symbols": bot.SYMBOLS, "timeframes": bot.TIMEFRAMES}
    return jsonify(market)

def market_loop():
    exchange = ccxt.binanceus({"enableRateLimit": True, "options": {"defaultType": "spot", "fetchCurrencies": False}})
    exchange.load_markets()
    while True:
        for symbol in SYMBOLS:
            try:
                if symbol not in exchange.markets:
                    continue
                # Real exchange OHLCV candles: one-minute interval, latest 120 bars.
                candles = exchange.fetch_ohlcv(symbol, timeframe="1m", limit=120)
                analysis = bot.analyze(candles)
                if not analysis:
                    continue
                results = []
                for tf in bot.TIMEFRAMES:
                    try:
                        a = bot.analyze(exchange.fetch_ohlcv(symbol, timeframe=tf, limit=100))
                        if a:
                            results.append(a)
                    except Exception as exc:
                        log.warning("Dashboard %s %s: %s", symbol, tf, exc)
                score = sum(x["score"] for x in results)
                signal = "BUY" if score >= 4 else "SELL" if score <= -4 else "WAIT"
                price = float(candles[-1][4])
                candle_data = [
                    {"time": int(c[0] // 1000), "open": float(c[1]), "high": float(c[2]),
                     "low": float(c[3]), "close": float(c[4]), "volume": float(c[5])}
                    for c in candles
                ]
                with LOCK:
                    DATA["prices"][symbol] = price
                    DATA["signals"][symbol] = {"signal": signal, "score": score,
                        "rsi": analysis.get("rsi"), "ema9": analysis.get("ema9"),
                        "ema21": analysis.get("ema21")}
                    DATA["candles"][symbol] = candle_data
                    DATA["history"].append({"time": datetime.now(timezone.utc).isoformat(),
                                            "symbol": symbol, "price": price})
                    DATA["history"] = DATA["history"][-240:]
                    DATA["updated_at"] = datetime.now(timezone.utc).isoformat()
            except Exception as exc:
                log.warning("Dashboard market update %s: %s", symbol, exc)
        time.sleep(15)

def start_background():
    threading.Thread(target=bot.main, name="paper-worker", daemon=True).start()
    threading.Thread(target=market_loop, name="dashboard-market", daemon=True).start()

start_background()
