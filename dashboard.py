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
LIVE_STATE_PATH = Path(os.getenv("LIVE_STATE_PATH", "/data/live_state.json"))
WORKER_THREAD = None
MARKET_THREAD = None
WORKER_ERROR = None
DATA = {"updated_at": None, "prices": {}, "signals": {}, "history": [], "candles": {}}
LOCK = threading.Lock()
SYMBOLS = bot.SYMBOLS

@app.get("/")
def home():
    return send_from_directory(".", "dashboard.html")

@app.get("/api/state")
def state():
    with LOCK:
        market = json.loads(json.dumps(DATA))
    market["mode"] = "LIVE MONEY ONLY" if bot.LIVE_TRADING else "LIVE MONEY ONLY - CONFIGURATION REQUIRED"
    try:
        live_state = json.loads(LIVE_STATE_PATH.read_text())
    except (OSError, json.JSONDecodeError):
        live_state = {}
    market["live"] = {
        "positions": live_state.get("positions", {}),
        "pending_order": live_state.get("pending_order"),
        "day": live_state.get("day"),
        "day_start_equity": live_state.get("day_start_equity"),
        "execution_enabled": bool(bot.LIVE_TRADING),
    }
    market["worker"] = {
        "running": bool(WORKER_THREAD and WORKER_THREAD.is_alive()),
        "market_running": bool(MARKET_THREAD and MARKET_THREAD.is_alive()),
        "error": WORKER_ERROR,
        "trading_authorized": bool(bot.LIVE_TRADE_PERMISSION_OK) if bot.LIVE_TRADING else False,
        "trading_authorization_error": bot.LIVE_TRADE_PERMISSION_ERROR if bot.LIVE_TRADING else "LIVE_TRADING is not enabled",
        "scan_seconds": bot.SCAN_SECONDS,
        "symbols": bot.SYMBOLS,
        "timeframes": bot.TIMEFRAMES,
    }
    try:
        lines = EVENT_PATH.read_text().splitlines()[-120:]
        market["events"] = [json.loads(line) for line in lines if line.strip()]
    except (OSError, json.JSONDecodeError):
        market["events"] = []
    market["pattern_performance"] = []
    market["trade_markers"] = []
    return jsonify(market)

def market_loop():
    exchange = ccxt.binanceus({"enableRateLimit": True, "options": {"defaultType": "spot", "fetchCurrencies": False}})
    exchange.load_markets()
    while True:
        for symbol in SYMBOLS:
            try:
                if symbol not in exchange.markets:
                    continue
                raw = exchange.fetch_ohlcv(symbol, timeframe="1m", limit=120)
                # Exact OHLCV values from Binance.US, converted to Lightweight Charts format.
                candles = [{"time": int(c[0] / 1000), "open": float(c[1]), "high": float(c[2]),
                            "low": float(c[3]), "close": float(c[4])} for c in raw]
                volumes = [{"time": int(c[0] / 1000), "value": float(c[5]),
                            "color": "#26a69a" if float(c[4]) >= float(c[1]) else "#ef5350"} for c in raw]
                analysis = bot.analyze(raw)
                if not analysis:
                    continue
                results = {}
                for tf in bot.TIMEFRAMES:
                    try:
                        a = analysis if tf == "1m" else bot.analyze(exchange.fetch_ohlcv(symbol, timeframe=tf, limit=100))
                        if a:
                            results[tf] = a
                    except Exception as exc:
                        log.warning("Dashboard %s %s: %s", symbol, tf, exc)
                score = sum(x["score"] for x in results.values())
                signal = analysis["candle_signal"]
                price = float(analysis["close"])
                with LOCK:
                    DATA["prices"][symbol] = price
                    DATA["signals"][symbol] = {"signal": signal, "score": score,
                        "reason": analysis.get("decision_reason"),
                        "pattern": analysis.get("pattern"),
                        "detected_patterns": analysis.get("detected_patterns", []),
                        "bullish_patterns": analysis.get("bullish_patterns", []),
                        "bearish_patterns": analysis.get("bearish_patterns", []),
                        "candle_shape": analysis.get("candle_shape", {}),
                        "sequence": analysis.get("sequence", {}),
                        "market_structure": analysis.get("market_structure", {}),
                        "support_zone": analysis.get("support_zone"),
                        "resistance_zone": analysis.get("resistance_zone"),
                        "signal_candle_time": analysis.get("candle_time"),
                        "timeframes": results}
                    DATA["candles"][symbol] = {"interval": "1m", "candles": candles, "volume": volumes}
                    DATA["history"].append({"time": datetime.now(timezone.utc).isoformat(),
                                            "symbol": symbol, "price": price})
                    DATA["history"] = DATA["history"][-240:]
                    DATA["updated_at"] = datetime.now(timezone.utc).isoformat()
            except Exception as exc:
                log.warning("Dashboard market update %s: %s", symbol, exc)
        time.sleep(max(15, min(30, bot.SCAN_SECONDS)))

def run_worker():
    global WORKER_ERROR
    try:
        bot.main()
    except Exception as exc:
        WORKER_ERROR = "{}: {}".format(type(exc).__name__, exc)
        log.exception("Trading worker stopped; no further orders will be submitted.")

def start_background():
    global WORKER_THREAD, MARKET_THREAD
    WORKER_THREAD = threading.Thread(target=run_worker, name="trading-worker", daemon=True)
    MARKET_THREAD = threading.Thread(target=market_loop, name="dashboard-market", daemon=True)
    WORKER_THREAD.start()
    MARKET_THREAD.start()

start_background()
