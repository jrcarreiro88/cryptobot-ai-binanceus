"""Validate and persist TradingView alerts for the single BTCUSD Pine strategy.

Webhook alerts are intents, not direct exchange orders. The live worker independently
recalculates the same Pine rules on the matching closed Binance.US candle before a BUY
can reach the existing order/OCO execution path.
"""
from __future__ import annotations

import hmac
import json
import math
import os
import sqlite3
import time
from pathlib import Path
from typing import Any


class WebhookConfigurationError(RuntimeError):
    pass


class WebhookAuthenticationError(PermissionError):
    pass


def database_path() -> Path:
    return Path(os.getenv("DB_PATH", "/data/live_daytrader.sqlite3"))


def ensure_alert_table(connection: sqlite3.Connection) -> None:
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS tradingview_alerts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            event_id TEXT NOT NULL UNIQUE,
            action TEXT NOT NULL,
            symbol TEXT NOT NULL,
            price REAL NOT NULL,
            bar_time_ms INTEGER NOT NULL,
            received_at REAL NOT NULL,
            status TEXT NOT NULL,
            result TEXT NOT NULL DEFAULT '',
            payload TEXT NOT NULL
        )
        """
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS idx_tradingview_alerts_status "
        "ON tradingview_alerts(status, id)"
    )


def validate_webhook_payload(
    payload: Any,
    *,
    now: float | None = None,
) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("O corpo do webhook precisa ser um objeto JSON.")

    configured_secret = os.getenv("WEBHOOK_SECRET", "").strip()
    if len(configured_secret) < 24:
        raise WebhookConfigurationError(
            "Configure WEBHOOK_SECRET no Railway com pelo menos 24 caracteres aleatórios."
        )
    supplied_secret = payload.get("secret")
    if not isinstance(supplied_secret, str) or not hmac.compare_digest(
        supplied_secret, configured_secret
    ):
        raise WebhookAuthenticationError("Senha do webhook inválida.")

    action = str(payload.get("action", "")).strip().lower()
    if action not in {"buy", "sell"}:
        raise ValueError("A ação precisa ser buy ou sell.")

    ticker = str(payload.get("ticker", "")).strip().upper()
    symbol = ticker.split(":")[-1].replace("/", "").replace("-", "")
    if symbol != "BTCUSD":
        raise ValueError(
            "Símbolo inválido. Use o gráfico BINANCEUS:BTCUSD, correspondente ao par Spot BTC/USD."
        )

    try:
        price = float(payload.get("price"))
    except (TypeError, ValueError):
        raise ValueError("Preço ausente ou inválido.") from None
    if not math.isfinite(price) or price <= 0:
        raise ValueError("Preço precisa ser um número positivo e finito.")

    try:
        bar_time_ms = int(payload.get("bar_time_ms"))
    except (TypeError, ValueError):
        raise ValueError("bar_time_ms ausente ou inválido.") from None
    if bar_time_ms <= 0:
        raise ValueError("bar_time_ms precisa ser positivo.")

    current_time = time.time() if now is None else float(now)
    max_age = max(60, int(os.getenv("TRADINGVIEW_ALERT_MAX_AGE_SECONDS", "180")))
    # Pine sends the candle OPEN timestamp. A closed 1m candle is therefore
    # expected to be roughly 60-180 seconds old when TradingView calls the webhook.
    candle_close_time = (bar_time_ms / 1000.0) + 60.0
    age = current_time - candle_close_time
    if age < -20:
        raise ValueError("Alerta aponta para um candle futuro.")
    if age > max_age:
        raise ValueError("Alerta expirado: envie somente alertas recentes de candle 1m.")

    event_id = str(payload.get("event_id") or f"{symbol}-{action}-{bar_time_ms}").strip()
    if not event_id or len(event_id) > 160:
        raise ValueError("event_id ausente ou muito longo.")

    # Never persist or log the shared secret.
    safe_payload = {key: value for key, value in payload.items() if key != "secret"}
    return {
        "event_id": event_id,
        "action": action,
        "symbol": symbol,
        "price": price,
        "bar_time_ms": bar_time_ms,
        "received_at": current_time,
        "status": "PENDING" if action == "buy" else "IGNORED_OCO_MANAGED",
        "result": (
            "Alerta SELL registrado; Stop Loss/Take Profit são executados pela OCO "
            "já colocada na Binance.US. Nenhuma venda avulsa será enviada."
            if action == "sell" else ""
        ),
        "payload": json.dumps(safe_payload, separators=(",", ":"), default=str),
    }


def persist_alert(db_path: str | Path, alert: dict[str, Any]) -> tuple[bool, str]:
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=10)
    try:
        ensure_alert_table(connection)
        cursor = connection.execute(
            """
            INSERT OR IGNORE INTO tradingview_alerts
            (event_id, action, symbol, price, bar_time_ms, received_at, status, result, payload)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                alert["event_id"], alert["action"], alert["symbol"], alert["price"],
                alert["bar_time_ms"], alert["received_at"], alert["status"],
                alert["result"], alert["payload"],
            ),
        )
        connection.commit()
        inserted = cursor.rowcount == 1
        if inserted:
            return True, str(alert["status"])
        row = connection.execute(
            "SELECT status FROM tradingview_alerts WHERE event_id=?",
            (alert["event_id"],),
        ).fetchone()
        return False, str(row[0]) if row else "DUPLICATE"
    finally:
        connection.close()
