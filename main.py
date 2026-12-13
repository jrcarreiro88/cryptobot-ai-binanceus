"""FastAPI ingress for the BTC 1m Blue Line strategy and read-only dashboard.

TradingView BUY alerts are queued and revalidated by live_trader.py against the
same closed Binance.US BTC/USD candle and Pine rules before the existing order
engine is allowed to submit an OCO-protected Spot order. This endpoint never
submits exchange orders itself.
"""
from __future__ import annotations

import logging
import os
import sqlite3
import threading
import time
from datetime import datetime, timezone
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse

from dashboard import HTML, dashboard_snapshot
from live_trader import BinanceUS, main as run_live_worker, stop_event
from webhook_alerts import (
    WebhookAuthenticationError,
    WebhookConfigurationError,
    database_path,
    ensure_alert_table,
    persist_alert,
    validate_webhook_payload,
)

log = logging.getLogger("btc-1m-webhook")
_worker_thread: threading.Thread | None = None
_worker_error: str | None = None


def _start_worker() -> None:
    global _worker_thread, _worker_error

    def runner() -> None:
        global _worker_error
        try:
            run_live_worker(serve_dashboard=False)
        except Exception as exc:
            _worker_error = str(exc)[:300]
            log.exception("Live strategy worker stopped unexpectedly.")

    if _worker_thread is not None and _worker_thread.is_alive():
        return
    stop_event.clear()
    _worker_error = None
    _worker_thread = threading.Thread(
        target=runner, name="btc-pine-live-worker", daemon=True
    )
    _worker_thread.start()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db = database_path()
    db.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(db, timeout=10)
    try:
        ensure_alert_table(connection)
        connection.commit()
    finally:
        connection.close()

    _start_worker()
    yield

    stop_event.set()
    if _worker_thread is not None:
        _worker_thread.join(timeout=8)


app = FastAPI(
    title="BTC 1m Spot Bot - Binance.US",
    description="TradingView webhook validated against the single Pine Blue Line strategy.",
    lifespan=lifespan,
)


def _live_mode_enabled() -> bool:
    return (
        os.getenv("DRY_RUN", "true").strip().lower() not in ("true", "1", "yes", "on")
        and os.getenv("LIVE_TRADING_ENABLED", "false").strip().lower() in ("true", "1", "yes", "on")
    )


def _live_strategy_enabled() -> bool:
    return os.getenv("LIVE_STRATEGY_ENABLED", "false").strip().lower() in ("true", "1", "yes", "on")


def _webhook_configured() -> bool:
    return len(os.getenv("WEBHOOK_SECRET", "").strip()) >= 24


@app.get("/", response_class=HTMLResponse)
def home() -> str:
    return HTML


@app.get("/health")
def health() -> dict[str, Any]:
    worker_alive = _worker_thread is not None and _worker_thread.is_alive()
    return {
        "ok": True,
        "service": "BTC 1m Spot Bot Binance.US",
        "worker": "running" if worker_alive else "stopped",
        "worker_error": _worker_error,
        "mode": "LIVE" if _live_mode_enabled() and _live_strategy_enabled() else "BLOCKED",
        "live_strategy_enabled": _live_strategy_enabled(),
        "webhook_configured": _webhook_configured(),
    }


@app.get("/api/dashboard")
def api_dashboard() -> dict[str, Any]:
    from live_trader import init_db

    connection = init_db()
    try:
        connection.execute("PRAGMA query_only = ON")
        public_api = BinanceUS("", "")
        return dashboard_snapshot(connection, public_api, _live_mode_enabled())
    finally:
        connection.close()


@app.get("/api/chart")
def api_chart() -> dict[str, Any]:
    """Return live public Binance.US BTC/USD candles plus the bot's active Pine levels."""
    from live_trader import init_db, load_state

    public_api = BinanceUS("", "")
    try:
        raw_bars = public_api.klines("1m", 120)
        current_price = float(public_api.ticker_price())
    except Exception:
        log.exception("Falha ao buscar candles públicos BTCUSD da Binance.US.")
        raise HTTPException(status_code=502, detail="Não foi possível atualizar os candles da Binance.US.") from None

    now_ms = int(time.time() * 1000)
    bars = [
        {
            "time": int(row[0] // 1000),
            "open": float(row[1]),
            "high": float(row[2]),
            "low": float(row[3]),
            "close": float(row[4]),
            "volume": float(row[5]),
            "closed": int(row[0]) + 60_000 <= now_ms,
        }
        for row in raw_bars
    ]

    connection = init_db()
    try:
        state = load_state(connection)
        position = state.get("position") or {}
        active_position = None
        if position.get("strategy_id") == "BTC_1M_SPOT_BLUE_MIDLINE_15":
            active_position = {
                "entry": float(position.get("entry", 0)),
                "stop": float(position.get("stop", 0)),
                "target": float(position.get("target", 0)),
                "breakeven_active": bool(position.get("breakeven_active")),
                "opened_at": position.get("opened_at"),
                "protection": position.get("protection", "UNKNOWN"),
            }
    finally:
        connection.close()

    return {
        "symbol": "BTCUSD",
        "venue": "Binance.US",
        "interval": "1m",
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "current_price": current_price,
        "bars": bars,
        "position": active_position,
        "last_signal": state.get("last_signal", "HOLD"),
    }


@app.post("/webhook", status_code=202)
async def tradingview_webhook(request: Request) -> dict[str, Any]:
    try:
        payload = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="JSON inválido.") from None

    try:
        alert = validate_webhook_payload(payload)
    except WebhookConfigurationError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from None
    except WebhookAuthenticationError:
        raise HTTPException(status_code=401, detail="Senha do webhook inválida.") from None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None

    try:
        inserted, status = persist_alert(database_path(), alert)
    except sqlite3.Error:
        log.exception("Não foi possível persistir alerta TradingView.")
        raise HTTPException(status_code=503, detail="Fila de alertas temporariamente indisponível.") from None

    if not inserted:
        return {
            "status": "duplicate",
            "event_id": alert["event_id"],
            "existing_status": status,
            "orders_sent_by_webhook": False,
        }

    log.info(
        "TRADINGVIEW_ALERT_RECEIVED | action=%s | symbol=%s | event_id=%s | status=%s",
        alert["action"], alert["symbol"], alert["event_id"], status,
    )
    return {
        "status": status.lower(),
        "event_id": alert["event_id"],
        "orders_sent_by_webhook": False,
        "message": (
            "BUY aguardando validação local da mesma estratégia Pine e do mesmo candle fechado."
            if alert["action"] == "buy"
            else "SELL registrado. A OCO da Binance.US administra Stop Loss e Take Profit; nenhuma venda avulsa foi enviada."
        ),
    }
