"""FastAPI ingress for the BTC 1m Blue Line strategy and read-only dashboard.

TradingView BUY alerts are queued and revalidated by live_trader.py against the
same closed Binance.US BTC/USD candle and Pine rules before the existing order
engine is allowed to submit an OCO-protected Spot order. This endpoint never
submits exchange orders itself.
"""
from __future__ import annotations

import json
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
        os.getenv("BOT_MODE", "paper").strip().lower() == "live"
        and os.getenv("DRY_RUN", "true").strip().lower() not in ("true", "1", "yes", "on")
        and os.getenv("LIVE_TRADING_ENABLED", "false").strip().lower() in ("true", "1", "yes", "on")
    )


def _paper_mode_enabled() -> bool:
    return os.getenv("BOT_MODE", "paper").strip().lower() == "paper"


def _live_strategy_enabled() -> bool:
    return os.getenv("LIVE_STRATEGY_ENABLED", "false").strip().lower() in ("true", "1", "yes", "on")


def _paper_strategy_enabled() -> bool:
    return os.getenv("PAPER_STRATEGY_ENABLED", "true").strip().lower() in ("true", "1", "yes", "on")


def _webhook_configured() -> bool:
    return len(os.getenv("WEBHOOK_SECRET", "").strip()) >= 24


def _safe_number(value: Any) -> float | None:
    try:
        number = float(value)
        return number if number == number and abs(number) != float("inf") else None
    except (TypeError, ValueError):
        return None


def chart_activity(connection: sqlite3.Connection, limit: int = 240) -> list[dict[str, Any]]:
    """Read recent strategy/execution events and expose only chart-safe fields."""
    labels = {
        "PINE_SCALPING_CANDIDATE": "Candle analisado pela Linha Azul",
        "LIVE_BUY_PROTECTED": "COMPRA executada · OCO confirmada",
        "LIVE_SELL": "VENDA executada",
        "PAPER_BUY_PROTECTED": "COMPRA simulada · OCO confirmada",
        "PAPER_SELL": "VENDA simulada",
        "PINE_BREAKEVEN_REQUESTED": "Breakeven solicitado",
        "PINE_BREAKEVEN_PROTECTED": "Breakeven protegido pela OCO",
        "BUY_NOT_FILLED": "Compra não executada",
        "PROTECTION_FAILED": "Falha ao proteger posição",
        "EMERGENCY_SELL": "Venda de emergência",
        "CRITICAL_UNPROTECTED_POSITION": "ALERTA · posição sem proteção",
        "OCO_REVIEW_REQUIRED": "ALERTA · revisar OCO",
        "CRITICAL_RESIDUAL_POSITION": "ALERTA · saldo residual",
        "BUY_CANDIDATE_BACKTEST_ONLY": "Compra bloqueada · estratégia não habilitada",
        "ENTRY_BLOCKED_OPEN_ORDERS": "Entrada bloqueada · há ordens abertas",
        "ENTRY_BLOCKED_BALANCE": "Entrada bloqueada · saldo insuficiente",
        "ORDER_TEST_REJECTED": "Ordem de teste rejeitada",
        "BUY_REJECTED": "Compra rejeitada pela corretora",
        "PINE_BREAKEVEN_REVIEW_REQUIRED": "ALERTA · revisar breakeven",
        "TRADINGVIEW_BUY_VALIDATED": "Alerta TradingView validado pelo robô",
    }
    markers = {
        "PINE_SCALPING_CANDIDATE": None,
        "LIVE_BUY_PROTECTED": "ENTRY",
        "LIVE_SELL": "EXIT",
        "PAPER_BUY_PROTECTED": "ENTRY",
        "PAPER_SELL": "EXIT",
        "PINE_BREAKEVEN_REQUESTED": "BREAKEVEN",
        "PINE_BREAKEVEN_PROTECTED": "BREAKEVEN",
        "BUY_NOT_FILLED": "BLOCKED",
        "PROTECTION_FAILED": "ALERT",
        "EMERGENCY_SELL": "ALERT",
        "CRITICAL_UNPROTECTED_POSITION": "ALERT",
        "OCO_REVIEW_REQUIRED": "ALERT",
        "CRITICAL_RESIDUAL_POSITION": "ALERT",
        "BUY_CANDIDATE_BACKTEST_ONLY": "BLOCKED",
        "ENTRY_BLOCKED_OPEN_ORDERS": "BLOCKED",
        "ENTRY_BLOCKED_BALANCE": "BLOCKED",
        "ORDER_TEST_REJECTED": "BLOCKED",
        "BUY_REJECTED": "BLOCKED",
        "PINE_BREAKEVEN_REVIEW_REQUIRED": "ALERT",
        "TRADINGVIEW_BUY_VALIDATED": "WEBHOOK",
    }

    items: list[dict[str, Any]] = []
    try:
        rows = connection.execute(
            "SELECT ts, kind, payload FROM live_events ORDER BY id DESC LIMIT ?",
            (max(1, min(int(limit), 500)),),
        ).fetchall()
    except sqlite3.Error:
        rows = []

    for ts, kind, raw_payload in rows:
        try:
            payload = json.loads(raw_payload or "{}")
            event_dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
            if event_dt.tzinfo is None:
                event_dt = event_dt.replace(tzinfo=timezone.utc)
            timestamp = event_dt.timestamp()
        except (TypeError, ValueError, json.JSONDecodeError):
            continue

        marker = markers.get(kind)
        signal = str(payload.get("signal", "")).upper()
        if kind == "PINE_SCALPING_CANDIDATE":
            marker = "BUY_SIGNAL" if signal == "BUY" else ("WAIT" if signal == "HOLD" else "MANAGE")
        bar_value = payload.get("bar_open_time_ms", payload.get("bar_time_ms", payload.get("bar")))
        bar_time = _safe_number(bar_value)
        if bar_time is not None:
            bar_time = bar_time / 1000.0 if bar_time > 100_000_000_000 else bar_time
        else:
            bar_time = timestamp

        plan = payload.get("plan") if isinstance(payload.get("plan"), dict) else {}
        price = _safe_number(
            payload.get("price", payload.get("close", payload.get("entry", payload.get("reference_entry"))))
        )
        stop = _safe_number(payload.get("stop", payload.get("initial_stop", plan.get("initial_stop"))))
        target = _safe_number(payload.get("target", payload.get("take_profit", plan.get("take_profit"))))
        breakeven = _safe_number(
            payload.get("breakeven_trigger_price", plan.get("breakeven_trigger_price"))
        )
        entry_price = _safe_number(payload.get("entry_price", payload.get("entry")))
        reason = str(payload.get("reason", payload.get("strategy_reason", "")))[:240]
        items.append({
            "timestamp": timestamp,
            "bar_time": bar_time,
            "kind": str(kind),
            "label": labels.get(kind, str(kind).replace("_", " ").title()),
            "marker": marker,
            "signal": signal or None,
            "price": price,
            "entry_price": entry_price,
            "stop": stop,
            "target": target,
            "breakeven": breakeven,
            "reason": reason,
        })

    # Include TradingView webhook intake/validation outcomes, without exposing the secret,
    # event payload, account balances, order IDs, or position size on the public dashboard.
    try:
        alerts = connection.execute(
            """
            SELECT action, price, bar_time_ms, received_at, status, result
            FROM tradingview_alerts
            ORDER BY id DESC LIMIT 40
            """
        ).fetchall()
    except sqlite3.Error:
        alerts = []
    for action, price, bar_time_ms, received_at, status, result in alerts:
        received = _safe_number(received_at)
        if received is None:
            continue
        alert_status = str(status)
        marker = "WEBHOOK" if alert_status in ("PENDING", "ORDER_SUBMITTED") else (
            "ALERT" if alert_status.startswith("REJECTED") or alert_status in ("EXPIRED", "REJECTED")
            else "BLOCKED"
        )
        bar = _safe_number(bar_time_ms)
        items.append({
            "timestamp": received,
            "bar_time": bar / 1000.0 if bar is not None else received,
            "kind": "TRADINGVIEW_ALERT",
            "label": "Webhook TradingView · " + str(action).upper() + " · " + alert_status,
            "marker": marker,
            "signal": str(action).upper(),
            "price": _safe_number(price),
            "entry_price": None,
            "stop": None,
            "target": None,
            "breakeven": None,
            "reason": str(result or alert_status)[:240],
        })

    items.sort(key=lambda item: item["timestamp"])
    return items[-300:]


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
        "mode": (
            "PAPER" if _paper_mode_enabled()
            else "LIVE" if _live_mode_enabled() and _live_strategy_enabled()
            else "BLOCKED"
        ),
        "live_strategy_enabled": _live_strategy_enabled(),
        "paper_strategy_enabled": _paper_strategy_enabled(),
        "webhook_configured": _webhook_configured(),
    }


@app.get("/api/dashboard")
def api_dashboard() -> dict[str, Any]:
    from live_trader import init_db

    connection = init_db()
    try:
        connection.execute("PRAGMA query_only = ON")
        public_api = BinanceUS("", "")
        execution_mode = "PAPER" if _paper_mode_enabled() else ("LIVE" if _live_mode_enabled() else "BLOCKED")
        return dashboard_snapshot(
            connection, public_api, True, execution_mode=execution_mode
        )
    finally:
        connection.close()


@app.get("/api/chart")
def api_chart() -> dict[str, Any]:
    """Return live Binance.US candles, exact Pine indicators, and buy/sell annotations."""
    from live_trader import init_db, load_state
    from pine_scalping_strategy import analyze as analyze_pine_scalping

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
    # The strategy signal is evaluated only from fully closed 1m candles, exactly like the worker.
    closed_candles = raw_bars[:-1] if raw_bars and int(raw_bars[-1][0]) + 60_000 > now_ms else raw_bars

    connection = init_db()
    try:
        state = load_state(connection)
        position = state.get("position") or {}
        pine_position = position if position.get("strategy_id") == "BTC_1M_SPOT_BLUE_MIDLINE_15" else None
        strategy_signal = analyze_pine_scalping(closed_candles, position=pine_position)
        active_position = None
        if pine_position:
            active_position = {
                "entry": float(position.get("entry", 0)),
                "stop": float(position.get("stop", 0)),
                "target": float(position.get("target", 0)),
                "breakeven": _safe_number(position.get("breakeven_trigger_price")),
                "breakeven_active": bool(position.get("breakeven_active")),
                "opened_at": position.get("opened_at"),
                "protection": position.get("protection", "UNKNOWN"),
            }
        activity = chart_activity(connection)
    finally:
        connection.close()

    plan = strategy_signal.get("plan") if isinstance(strategy_signal.get("plan"), dict) else None
    return {
        "symbol": "BTCUSD",
        "venue": "Binance.US",
        "interval": "1m",
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "current_price": current_price,
        "bars": bars,
        "position": active_position,
        "strategy_signal": {
            "signal": strategy_signal.get("signal", "HOLD"),
            "reason": strategy_signal.get("reason", ""),
            "bar_open_time_ms": strategy_signal.get("bar_open_time_ms"),
            "close": strategy_signal.get("close"),
            "ema_fast": strategy_signal.get("ema_fast"),
            "ema_slow": strategy_signal.get("ema_slow"),
            "rsi": strategy_signal.get("rsi"),
            "volume_ratio": strategy_signal.get("volume_ratio"),
            "mid_line": strategy_signal.get("mid_line"),
            "range_high": strategy_signal.get("range_high"),
            "range_low": strategy_signal.get("range_low"),
            "atr": strategy_signal.get("atr"),
            "plan": plan,
        },
        "last_signal": state.get("last_signal", "HOLD"),
        "activity": activity,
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
