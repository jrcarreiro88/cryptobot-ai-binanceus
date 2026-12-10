"""Standalone Turtle-only worker entrypoint.

The first isolated release intentionally runs paper mode only. It has no imports
from the legacy bot or legacy order executor. Live mode is blocked at startup
until actual-balance reconciliation and exchange-side protective orders are
integrated and validated.
"""
import json
import logging
import os
import signal
import time
from pathlib import Path

import ccxt

import turtle_exchange_filters
import turtle_trading

LOG = logging.getLogger("turtle-only")
SYMBOL = "BTC/USD"
STATE_PATH = Path(os.getenv("TURTLE_STATE_PATH", "/data/turtle_only_state.json"))
STARTING_CASH = float(os.getenv("TURTLE_STARTING_CASH_USD", "100"))
FEE_RATE = float(os.getenv("TURTLE_FEE_RATE", "0.001"))
RISK_FRACTION = float(os.getenv("TURTLE_RISK_FRACTION", "0.01"))
MAX_ORDER_USD = float(os.getenv("TURTLE_MAX_ORDER_USD", "5"))
MAX_EXPOSURE_USD = float(os.getenv("TURTLE_MAX_EXPOSURE_USD", "25"))
POLL_SECONDS = max(5, int(os.getenv("TURTLE_POLL_SECONDS", "30")))
STOP = False


def _stop(_signum, _frame):
    global STOP
    STOP = True


def _load_state():
    try:
        state = json.loads(STATE_PATH.read_text())
    except FileNotFoundError:
        state = turtle_trading.initial_state(STARTING_CASH)
    if not isinstance(state, dict) or state.get("version") != 2:
        raise RuntimeError("Turtle state invalid or incompatible; refusing to continue.")
    return state


def _save_state(state):
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    temp = STATE_PATH.with_suffix(".tmp")
    temp.write_text(json.dumps(state, indent=2, sort_keys=True))
    os.replace(temp, STATE_PATH)


def run_once(exchange):
    now_ms = exchange.milliseconds()
    candles = exchange.fetch_ohlcv(SYMBOL, timeframe="1d", limit=100)
    completed = [row for row in candles if int(row[0]) + 86_400_000 <= now_ms]
    forming = [row for row in candles if int(row[0]) + 86_400_000 > now_ms]
    if len(completed) < 56:
        LOG.warning("Aguardando 56 candles diários fechados; recebidos=%d", len(completed))
        return
    ticker = exchange.fetch_ticker(SYMBOL)
    price = float(ticker.get("last") or 0)
    if price <= 0:
        raise RuntimeError("Ticker BTC/USD inválido.")
    market = exchange.market(SYMBOL)
    rules = turtle_exchange_filters.extract_market_rules(market)
    if rules["tick_size"] <= 0 or rules["min_notional"] <= 0:
        raise RuntimeError("Filtros públicos de mercado incompletos; ciclo bloqueado.")
    state = _load_state()
    position = state.get("position")
    cash = float(state.get("cash_usd", 0))
    equity = cash + (float(position.get("qty", 0)) * price if position else 0)
    next_state, intents = turtle_trading.on_price(
        completed, state, price, equity,
        max_order_usd=MAX_ORDER_USD,
        max_exposure_usd=MAX_EXPOSURE_USD,
        risk_fraction=RISK_FRACTION,
        fee_rate=FEE_RATE,
        min_notional_usd=float(rules["min_notional"]),
        max_units=4,
        tick_size=float(rules["tick_size"]),
        bar_open=float(forming[-1][1]) if forming else None,
    )
    next_state["last_daily_candle"] = int(completed[-1][0])
    _save_state(next_state)
    for intent in intents:
        LOG.info("TURTLE_PAPER %s", json.dumps(intent, sort_keys=True))
    LOG.info("Ciclo concluído | preço=%.2f | equity_paper=%.2f | posição=%s",
             price, equity, bool(next_state.get("position")))


def main():
    if os.getenv("TURTLE_LIVE_TRADING", "false").strip().lower() == "true":
        raise RuntimeError(
            "LIVE bloqueado: o executor ainda não está integrado ao ciclo Turtle "
            "com reconciliação de saldos/fills e ordens protetivas nativas. "
            "Nenhuma ordem real será enviada."
        )
    if os.getenv("TURTLE_PAPER_TRADING", "true").strip().lower() != "true":
        raise RuntimeError("Defina TURTLE_PAPER_TRADING=true até a validação LIVE.")
    exchange = ccxt.binanceus({"enableRateLimit": True, "options": {"defaultType": "spot"}})
    exchange.load_markets()
    if SYMBOL not in exchange.markets:
        raise RuntimeError("BTC/USD não está disponível no catálogo Spot Binance.US.")
    LOG.info("Turtle-only iniciado em PAPER; nenhum executor legado é carregado.")
    while not STOP:
        try:
            run_once(exchange)
        except Exception:
            LOG.exception("Falha no ciclo Turtle; nenhuma ordem real foi enviada.")
        for _ in range(POLL_SECONDS):
            if STOP:
                break
            time.sleep(1)


if __name__ == "__main__":
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    main()
