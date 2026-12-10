import json
import logging
import os
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import ccxt
from flask import Flask, jsonify, send_from_directory
import bot
from worker_supervisor import supervise_worker

logging.basicConfig(level=logging.INFO, stream=sys.stdout)
log = logging.getLogger("cryptobot-dashboard")
app = Flask(__name__)
EVENT_PATH = Path(os.getenv("EVENT_PATH", "/data/events.jsonl"))
LIVE_STATE_PATH = Path(os.getenv("LIVE_STATE_PATH", "/data/live_state.json"))
WORKER_THREAD = None
MARKET_THREAD = None
AUDIT_THREAD = None
WORKER_ERROR = None
WORKER_RESTART_COUNT = 0
WORKER_LAST_RESTART_AT = None
WORKER_LAST_START_AT = None
WORKER_BACKOFF_SECONDS = 0
STOP_EVENT = threading.Event()
MONITOR_STATUS = {"checked_at": None, "status": "starting"}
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
        "max_position_usd": bot.MAX_POSITION,
        "max_total_exposure_usd": bot.MAX_TOTAL_EXPOSURE,
        "current_exposure_usd": round(sum(float(pos.get("cost", 0)) for pos in paper.get("position", {}).values()), 2),
        "daily_loss_limit_usd": bot.DAILY_LOSS_LIMIT,
        "remaining_daily_loss_usd": round(max(0.0, bot.DAILY_LOSS_LIMIT + float(paper.get("daily_pnl", 0))), 2),
    }
    market["mode"] = "LIVE CONFIGURED" if bot.LIVE_TRADING else "PAPER ONLY"
    market["exchange"] = "Binance.US"
    try:
        live_state = json.loads(LIVE_STATE_PATH.read_text())
    except (OSError, json.JSONDecodeError):
        live_state = {}
    live_positions = live_state.get("positions", {})
    btc_price = float(market.get("prices", {}).get("BTC/USD") or 0)
    unrealized_pnl = 0.0
    for pos in live_positions.values():
        qty = float(pos.get("qty") or 0)
        cost = float(pos.get("cost") or 0)
        entry_fee = pos.get("entry_fee_usd")
        if entry_fee is None:
            unrealized_pnl = None
            break
        unrealized_pnl += qty * btc_price - cost - float(entry_fee or 0)
    realized_pnl = live_state.get("realized_pnl_usd")
    fees_paid = live_state.get("fees_paid_usd")
    fee_incomplete = any(not trade.get("fee_complete", False)
                         for trade in live_state.get("closed_trades", []))
    if live_state.get("bootstrap", {}).get("fee_known") is False:
        fee_incomplete = True
    total_pnl = (float(realized_pnl or 0) + float(unrealized_pnl or 0)
                 if unrealized_pnl is not None else None)
    market["live"] = {
        "positions": live_positions,
        "pending_order": live_state.get("pending_order"),
        "day": live_state.get("day"),
        "day_start_equity": live_state.get("day_start_equity"),
        "realized_pnl_usd": realized_pnl,
        "unrealized_pnl_usd": unrealized_pnl,
        "total_pnl_usd": total_pnl,
        "fees_paid_usd": fees_paid,
        "fees_incomplete": fee_incomplete,
        "closed_trades": live_state.get("closed_trades", [])[-20:],
        "bootstrap": live_state.get("bootstrap", {}),
    }
    heartbeat_at = bot.WORKER_HEARTBEAT_AT
    heartbeat_age = None
    if heartbeat_at:
        try:
            heartbeat_age = max(0.0, (datetime.now(timezone.utc) - datetime.fromisoformat(heartbeat_at)).total_seconds())
        except (TypeError, ValueError):
            heartbeat_age = None
    with LOCK:
        monitor_status = json.loads(json.dumps(MONITOR_STATUS))
    market["monitor"] = monitor_status
    market["worker"] = {
        "running": bool(WORKER_THREAD and WORKER_THREAD.is_alive()),
        "trading_active": bool(heartbeat_age is not None and heartbeat_age <= 120 and bot.running),
        "heartbeat_at": heartbeat_at,
        "heartbeat_age_seconds": round(heartbeat_age, 1) if heartbeat_age is not None else None,
        "restart_count": WORKER_RESTART_COUNT,
        "last_restart_at": WORKER_LAST_RESTART_AT,
        "last_start_at": WORKER_LAST_START_AT,
        "restart_backoff_seconds": WORKER_BACKOFF_SECONDS,
        "market_running": bool(MARKET_THREAD and MARKET_THREAD.is_alive()),
        "error": WORKER_ERROR,
        "trading_authorized": bool(bot.LIVE_TRADE_PERMISSION_OK) if bot.LIVE_TRADING else False,
        "trading_authorization_error": bot.LIVE_TRADE_PERMISSION_ERROR if bot.LIVE_TRADING else None,
        "scan_seconds": bot.SCAN_SECONDS,
        "symbols": bot.SYMBOLS,
        "timeframes": bot.TIMEFRAMES,
    }
    try:
        lines = EVENT_PATH.read_text().splitlines()[-120:]
        market["events"] = [json.loads(line) for line in lines if line.strip()]
    except (OSError, json.JSONDecodeError):
        market["events"] = []
    # Keep a longer audit trail for pattern attribution and realized paper outcomes.
    try:
        audit_events = [json.loads(line) for line in EVENT_PATH.read_text().splitlines()[-1000:] if line.strip()]
    except (OSError, json.JSONDecodeError):
        audit_events = market["events"]
    pattern_results = {}
    for event in audit_events:
        if event.get("type") != "paper_sell":
            continue
        pnl = float(event.get("pnl", 0) or 0)
        patterns = event.get("entry_patterns") or ["sem_padrao_atribuido"]
        for pattern_name in set(patterns):
            row = pattern_results.setdefault(pattern_name, {"trades": 0, "wins": 0, "losses": 0, "realized_pnl": 0.0})
            row["trades"] += 1
            row["wins"] += int(pnl > 0)
            row["losses"] += int(pnl <= 0)
            row["realized_pnl"] += pnl
    market["pattern_performance"] = [
        {"pattern": name, **{**values, "win_rate": round(values["wins"] / values["trades"] * 100, 1),
                             "realized_pnl": round(values["realized_pnl"], 4)}}
        for name, values in sorted(pattern_results.items(), key=lambda item: item[1]["realized_pnl"], reverse=True)
    ]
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
    return jsonify(market)

def market_loop():
    exchange = ccxt.binanceus({"enableRateLimit": True, "options": {"defaultType": "spot", "fetchCurrencies": False}})
    exchange.load_markets()
    while True:
        for symbol in SYMBOLS:
            try:
                if symbol not in exchange.markets:
                    continue
                raw = exchange.fetch_ohlcv(symbol, timeframe="1m", limit=1000)
                # Exact OHLCV values from Binance.US, converted to Lightweight Charts format.
                candles = [{"time": int(c[0] / 1000), "open": float(c[1]), "high": float(c[2]),
                            "low": float(c[3]), "close": float(c[4])} for c in raw]
                volumes = [{"time": int(c[0] / 1000), "value": float(c[5]),
                            "color": "#26a69a" if float(c[4]) >= float(c[1]) else "#ef5350"} for c in raw]
                analysis = bot.analyze(raw)
                if not analysis:
                    continue
                if symbol == "BTC/USD":
                    try:
                        session_candles = bot.fetch_utc_session_ohlcv(exchange, symbol)
                    except Exception as exc:
                        log.warning("Dashboard BTC 1M Pro session VWAP data unavailable: %s", exc)
                        session_candles = []
                    bot.attach_btc_1m_pro(analysis, raw, symbol, session_candles)
                results = {}
                for tf in bot.TIMEFRAMES:
                    try:
                        a = analysis if tf == "1m" else bot.analyze(exchange.fetch_ohlcv(symbol, timeframe=tf, limit=100))
                        if a:
                            results[tf] = a
                    except Exception as exc:
                        log.warning("Dashboard %s %s: %s", symbol, tf, exc)
                score = sum(x["score"] for x in results.values())
                decision = bot.multi_timeframe_decision(results)
                signal = decision["signal"]
                price = float(analysis["close"])
                with LOCK:
                    DATA["prices"][symbol] = price
                    DATA["signals"][symbol] = {"signal": signal, "score": score,
                        "reason": decision.get("reason"),
                        "multi_timeframe": decision,
                        "indicators": analysis.get("indicators", {}),
                        "pattern": analysis.get("pattern"),
                        "detected_patterns": analysis.get("detected_patterns", []),
                        "advanced_patterns": analysis.get("advanced_patterns", []),
                        "qualified_advanced_patterns": analysis.get("qualified_advanced_patterns", {}),
                        "btc_1m_pro": analysis.get("btc_1m_pro", {}),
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

def _worker_start(restart_count):
    global WORKER_LAST_START_AT, WORKER_BACKOFF_SECONDS
    WORKER_LAST_START_AT = datetime.now(timezone.utc).isoformat()
    WORKER_BACKOFF_SECONDS = 0
    log.info("Trading worker supervisor starting attempt; prior_restarts=%s.", restart_count)


def _worker_failure(exc, restart_count, delay):
    global WORKER_ERROR, WORKER_RESTART_COUNT, WORKER_LAST_RESTART_AT, WORKER_BACKOFF_SECONDS
    WORKER_ERROR = "{}: {}".format(type(exc).__name__, exc)
    WORKER_RESTART_COUNT = restart_count
    WORKER_LAST_RESTART_AT = datetime.now(timezone.utc).isoformat()
    WORKER_BACKOFF_SECONDS = delay
    log.exception("Trading worker failed; supervisor will retry in %ss. Any ambiguous pending order remains protected.", delay)


def run_worker():
    supervise_worker(
        bot.main,
        stop_event=STOP_EVENT,
        should_stop=lambda: not bot.running,
        on_start=_worker_start,
        on_failure=_worker_failure,
        backoff_base=5,
        backoff_max=60,
    )


def audit_loop():
    """Read-only five-minute audit. It never calls exchange order methods."""
    global MONITOR_STATUS
    while not STOP_EVENT.wait(300):
        heartbeat_at = bot.WORKER_HEARTBEAT_AT
        heartbeat_age = None
        if heartbeat_at:
            try:
                heartbeat_age = max(0.0, (datetime.now(timezone.utc) - datetime.fromisoformat(heartbeat_at)).total_seconds())
            except (TypeError, ValueError):
                heartbeat_age = None
        try:
            live_state = json.loads(LIVE_STATE_PATH.read_text())
        except (OSError, json.JSONDecodeError):
            live_state = {}
        pending = bool(live_state.get("pending_order"))
        supervisor_alive = bool(WORKER_THREAD and WORKER_THREAD.is_alive())
        if pending:
            status = "attention_pending_order"
        elif not supervisor_alive or heartbeat_age is None or heartbeat_age > 120:
            status = "worker_stale_or_restarting"
        else:
            status = "healthy"
        audit = {
            "checked_at": datetime.now(timezone.utc).isoformat(),
            "status": status,
            "supervisor_alive": supervisor_alive,
            "heartbeat_at": heartbeat_at,
            "heartbeat_age_seconds": round(heartbeat_age, 1) if heartbeat_age is not None else None,
            "pending_order": pending,
            "tracked_positions": len(live_state.get("positions", {})),
            "daily_pnl_usd": live_state.get("daily_pnl"),
            "fees_paid_usd": live_state.get("fees_paid_usd"),
            "risk_limits_usd": {"per_order": 5.0, "exposure": 25.0, "daily_loss": 10.0},
            "read_only": True,
        }
        with LOCK:
            MONITOR_STATUS = audit
        if status == "healthy":
            log.info("5-minute read-only audit: healthy; heartbeat_age=%.1fs tracked_positions=%s.",
                     heartbeat_age, audit["tracked_positions"])
        else:
            log.warning("5-minute read-only audit: status=%s heartbeat_age=%s pending_order=%s. No orders were sent.",
                        status, heartbeat_age, pending)


def start_background():
    global WORKER_THREAD, MARKET_THREAD, AUDIT_THREAD
    WORKER_THREAD = threading.Thread(target=run_worker, name="trading-worker-supervisor", daemon=True)
    MARKET_THREAD = threading.Thread(target=market_loop, name="dashboard-market", daemon=True)
    AUDIT_THREAD = threading.Thread(target=audit_loop, name="five-minute-read-only-audit", daemon=True)
    WORKER_THREAD.start()
    MARKET_THREAD.start()
    AUDIT_THREAD.start()

start_background()
