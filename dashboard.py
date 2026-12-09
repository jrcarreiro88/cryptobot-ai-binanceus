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
    market["paper"] = {
        "balance": paper.get("balance", bot.START_BALANCE),
        "daily_pnl": paper.get("daily_pnl", 0),
        "positions": paper.get("position", {}),
        "starting_balance": bot.START_BALANCE,
    }
    market["mode"] = "PAPER ONLY"
    market["exchange"] = "Binance.US"
    try:
        lines = EVENT_PATH.read_text().splitlines()[-120:]
        market["events"] = [json.loads(line) for line in lines if line.strip()]
    except (OSError, json.JSONDecodeError):
        market["events"] = []
    # Put actual simulated executions on the same timeline as the market candles.
    market["trade_markers"] = []
    for event in market["events"]:
        if event.get("type") not in ("paper_buy", "paper_sell") or not event.get("time") or not event.get("price"):
            continue
        try:
            stamp = datetime.fromisoformat(event["time"].replace("Z", "+00:00")).timestamp()
            is_buy = event["type"] == "paper_buy"
            market["trade_markers"].append({
                "symbol": event.get("symbol"),
                "time": int(stamp // 60 * 60),
                "position": "belowBar" if is_buy else "aboveBar",
                "color": "#20d69a" if is_buy else "#ff647a",
                "shape": "arrowUp" if is_buy else "arrowDown",
                "text": ("COMPRA" if is_buy else "VENDA") + " simulada"
            })
        except (TypeError, ValueError, OverflowError):
            continue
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
                signal = "BUY" if score >= 4 else "SELL" if score <= -4 else "WAIT"
                price = float(analysis["close"])
                with LOCK:
                    DATA["prices"][symbol] = price
                    DATA["signals"][symbol] = {"signal": signal, "score": score,
                        "rsi": analysis.get("rsi"), "ema9": analysis.get("ema9"),
                        "ema21": analysis.get("ema21"), "timeframes": results}
                    DATA["candles"][symbol] = {"interval": "1m", "candles": candles, "volume": volumes}
                    DATA["history"].append({"time": datetime.now(timezone.utc).isoformat(),
                                            "symbol": symbol, "price": price})
                    DATA["history"] = DATA["history"][-240:]
                    DATA["updated_at"] = datetime.now(timezone.utc).isoformat()
            except Exception as exc:
                log.warning("Dashboard market update %s: %s", symbol, exc)
        time.sleep(max(15, min(30, bot.SCAN_SECONDS)))

def start_background():
    threading.Thread(target=bot.main, name="paper-worker", daemon=True).start()
    threading.Thread(target=market_loop, name="dashboard-market", daemon=True).start()

start_background()
