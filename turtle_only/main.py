"""Standalone BTC 1M Pro worker entrypoint.

The isolated release intentionally runs paper mode only. Live mode remains
fail-closed until exchange balance reconciliation, fill accounting and native
protective orders have been integrated and independently tested.
"""
import json
import logging
import os
import signal
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import ccxt

try:
    import btc_1m_worker
except ModuleNotFoundError:
    from turtle_only import btc_1m_worker

import turtle_trading

LOG = logging.getLogger("btc-1m-pro")
SYMBOL = "BTC/USD"
STATE_PATH = Path(os.getenv("TURTLE_STATE_PATH", "/data/turtle_only_state.json"))
STARTING_CASH = min(25.0, max(0.0, float(os.getenv("TURTLE_STARTING_CASH_USD", "25"))))
FEE_RATE = float(os.getenv("TURTLE_FEE_RATE", "0.001"))
RISK_FRACTION = min(0.01, max(0.0, float(os.getenv("TURTLE_RISK_FRACTION", "0.01"))))
MAX_ORDER_USD = min(5.0, max(0.0, float(os.getenv("TURTLE_MAX_ORDER_USD", "5"))))
MAX_EXPOSURE_USD = min(25.0, max(0.0, float(os.getenv("TURTLE_MAX_EXPOSURE_USD", "25"))))
MAX_DAILY_LOSS_USD = min(10.0, max(0.0, float(os.getenv("TURTLE_MAX_DAILY_LOSS_USD", "10"))))
POLL_SECONDS = max(5, int(os.getenv("TURTLE_POLL_SECONDS", "30")))
STOP = False


def _stop(_signum, _frame):
    global STOP
    STOP = True


def check_private_api():
    """Verify Binance.US API-key authentication using read-only account access.

    This deliberately does not submit orders or print balances/secrets. A
    failed private check does not interrupt PAPER market-data operation.
    """
    api_key = os.getenv("BINANCE_API_KEY", "").strip()
    api_secret = os.getenv("BINANCE_API_SECRET", "").strip()
    if not api_key or not api_secret:
        LOG.warning("BINANCE_PRIVATE_API status=NOT_CONFIGURED; API keys missing.")
        return "NOT_CONFIGURED"

    try:
        private_exchange = ccxt.binanceus({
            "apiKey": api_key,
            "secret": api_secret,
            "enableRateLimit": True,
            "options": {"defaultType": "spot"},
        })
        private_exchange.load_markets()
        balance = private_exchange.fetch_balance()
        if not isinstance(balance, dict) or not isinstance(balance.get("free"), dict):
            raise RuntimeError("Invalid authenticated balance response.")
        # Validate that the expected account asset fields can be read without
        # exposing their values in application logs.
        for asset in ("USD", "BTC"):
            value = balance["free"].get(asset, 0) or 0
            if not isinstance(value, (int, float, str)):
                raise RuntimeError("Invalid account asset value.")
            float(value)

        # Binance.US GET /api/v3/account reports account-level permissions.
        # This is a signed read-only request; it never places an order.
        account_info = private_exchange.private_get_account()
        can_trade = account_info.get("canTrade")
        can_withdraw = account_info.get("canWithdraw")
        if not isinstance(can_trade, bool) or not isinstance(can_withdraw, bool):
            raise RuntimeError("Account permissions missing from authenticated response.")
        status = "AUTHENTICATED_TRADE_ENABLED" if can_trade else "AUTHENTICATED_READ_ONLY"
        LOG.info(
            "BINANCE_PRIVATE_API status=%s can_trade=%s can_withdraw=%s",
            status, can_trade, can_withdraw
        )
        if can_withdraw:
            LOG.warning("BINANCE_PRIVATE_API security_warning=WITHDRAWALS_ENABLED; LIVE must remain disabled.")
        return status
    except Exception as exc:
        # Exception messages may contain request details; log only the class.
        LOG.error("BINANCE_PRIVATE_API status=FAILED error_type=%s", type(exc).__name__)
        return "FAILED"


def _load_state():
    try:
        state = json.loads(STATE_PATH.read_text())
    except FileNotFoundError:
        state = turtle_trading.initial_state(STARTING_CASH)
    if not isinstance(state, dict) or state.get("version") != 2:
        raise RuntimeError("Turtle state invalid or incompatible; refusing to continue.")

    # Migrate only a demonstrably untouched paper ledger. Never rewrite a
    # position, trade history, realized PnL or fees to make the balance look new.
    pristine = (
        state.get("position") is None
        and not state.get("trades")
        and abs(float(state.get("realized_pnl_usd", 0.0))) < 1e-9
        and abs(float(state.get("fees_paid_usd", 0.0))) < 1e-9
    )
    if pristine and not state.get("paper_starting_cash_migrated"):
        state["cash_usd"] = STARTING_CASH
        state["paper_starting_cash_migrated"] = True
    state.setdefault("daily_guard", None)
    return state


def _save_state(state):
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    temp = STATE_PATH.with_suffix(".tmp")
    temp.write_text(json.dumps(state, indent=2, sort_keys=True))
    os.replace(temp, STATE_PATH)


def _utc_day():
    return datetime.now(timezone.utc).date().isoformat()


def run_once(exchange):
    """Run the BTC 1M Pro strategy in paper mode only."""
    btc_1m_worker.run_once(exchange)


def main():
    if os.getenv("TURTLE_LIVE_TRADING", "false").strip().lower() == "true":
        raise RuntimeError(
            "LIVE bloqueado: faltam reconciliação de saldo real, integração "
            "transacional de fills/taxas e ordens protetivas nativas testadas. "
            "Nenhuma ordem real será enviada."
        )
    if os.getenv("TURTLE_PAPER_TRADING", "true").strip().lower() != "true":
        raise RuntimeError("Defina TURTLE_PAPER_TRADING=true até a validação LIVE.")
    exchange = ccxt.binanceus({"enableRateLimit": True, "options": {"defaultType": "spot"}})
    exchange.load_markets()
    if SYMBOL not in exchange.markets:
        raise RuntimeError("BTC/USD não está disponível no catálogo Spot Binance.US.")
    private_status = check_private_api()
    LOG.info(
        "BTC 1M Pro iniciado em PAPER | capital=%.2f | ordem_max=%.2f | "
        "exposição_max=%.2f | perda_diária_max=%.2f | LIVE bloqueado | private_api=%s",
        STARTING_CASH, MAX_ORDER_USD, MAX_EXPOSURE_USD, MAX_DAILY_LOSS_USD,
        private_status
    )
    while not STOP:
        try:
            run_once(exchange)
        except Exception:
            LOG.exception("Falha no ciclo BTC 1M Pro; nenhuma ordem real foi enviada.")
        for _ in range(POLL_SECONDS):
            if STOP:
                break
            time.sleep(1)


if __name__ == "__main__":
    logging.basicConfig(
        stream=sys.stdout,
        level=os.getenv("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    main()
