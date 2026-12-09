"""Guarded live execution for Binance.US Spot.

Live orders are impossible unless LIVE_TRADING=true. A pending order is never
resent automatically: the operator must reconcile it with the exchange first.
"""
import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path

log = logging.getLogger("cryptobot.live")
STATE = Path(os.getenv("LIVE_STATE_PATH", "/data/live_state.json"))
MAX_FRACTION = 0.10
DAILY_LOSS_FRACTION = 0.02


def _read():
    try:
        data = json.loads(STATE.read_text())
        if data.get("pending_order"):
            raise RuntimeError("Unreconciled live order exists; refusing further orders.")
        return data
    except FileNotFoundError:
        return {"day": "", "day_start_equity": None, "positions": {}, "pending_order": None}
    except json.JSONDecodeError as exc:
        raise RuntimeError("Live state file is corrupt; refusing to trade.") from exc


def _save(data):
    STATE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2))
    tmp.replace(STATE)


def _balance(exchange):
    # Private endpoint. Never log or return credentials.
    return exchange.fetch_balance()


def _equity_usd(exchange, balance, tracked_positions):
    total = float((balance.get("total") or {}).get("USD") or 0)
    # Value only assets owned/tracked by this bot; untracked assets are excluded,
    # which is conservative for position sizing.
    for symbol, pos in tracked_positions.items():
        base = symbol.split("/")[0]
        amount = float((balance.get("total") or {}).get(base) or 0)
        if amount > 0:
            ticker = exchange.fetch_ticker(symbol)
            total += amount * float(ticker["last"])
    return total


def validate_private_connection(exchange):
    balance = _balance(exchange)
    usd = float((balance.get("free") or {}).get("USD") or 0)
    log.info("Binance.US private API authenticated; free USD balance=%.2f. No order was placed.", usd)
    return usd


def process_signal(exchange, symbol, signal, reference_price):
    if os.getenv("LIVE_TRADING", "false").lower() != "true":
        raise RuntimeError("Live execution called while LIVE_TRADING is not true.")
    if not symbol.endswith("/USD"):
        log.warning("LIVE BLOCK: unsupported quote currency for %s", symbol)
        return

    state = _read()
    balance = _balance(exchange)
    market = exchange.market(symbol)
    ticker = exchange.fetch_ticker(symbol)
    price = float(ticker["last"] or reference_price)
    if price <= 0:
        raise RuntimeError("Invalid market price; refusing order.")

    today = datetime.now(timezone.utc).date().isoformat()
    equity = _equity_usd(exchange, balance, state["positions"])
    if state.get("day") != today:
        state["day"] = today
        state["day_start_equity"] = equity
        _save(state)
    baseline = float(state.get("day_start_equity") or equity)
    if baseline <= 0:
        raise RuntimeError("Could not establish positive daily equity baseline.")
    daily_pnl = equity - baseline
    daily_loss_limit = baseline * DAILY_LOSS_FRACTION
    loss_stop = daily_pnl <= -daily_loss_limit
    log.info("LIVE risk check %s equity=%.2f daily_pnl=%.2f daily_stop=%.2f",
             symbol, equity, daily_pnl, daily_loss_limit)

    position = state["positions"].get(symbol)
    if signal == "BUY":
        if loss_stop:
            log.warning("LIVE BLOCK BUY: daily loss limit reached.")
            return
        if position:
            return
        free_usd = float((balance.get("free") or {}).get("USD") or 0)
        spend = min(equity * MAX_FRACTION, free_usd)
        limits = market.get("limits") or {}
        min_cost = ((limits.get("cost") or {}).get("min")) or 1.0
        if spend < float(min_cost):
            log.warning("LIVE BLOCK BUY: available USD %.2f below market minimum %.2f", spend, min_cost)
            return
        amount = float(exchange.amount_to_precision(symbol, spend / price))
        if amount <= 0 or amount * price > spend * 1.001:
            log.warning("LIVE BLOCK BUY: rounded quantity invalid or exceeds risk cap.")
            return
        # Persist intent before submitting. If the process crashes, it will not
        # submit a duplicate; manual exchange reconciliation is required.
        state["pending_order"] = {"symbol": symbol, "side": "buy", "amount": amount,
                                  "created_at": datetime.now(timezone.utc).isoformat()}
        _save(state)
        order = exchange.create_order(symbol, "market", "buy", amount)
        order_id = order.get("id")
        if order_id:
            order = exchange.fetch_order(order_id, symbol)
        filled = float(order.get("filled") or 0)
        cost = float(order.get("cost") or (filled * float(order.get("average") or price)))
        if order.get("status") != "closed" or filled <= 0 or filled + 1e-12 < amount:
            raise RuntimeError("Buy order is not fully closed; pending order retained for manual reconciliation.")
        state["positions"][symbol] = {"qty": filled, "cost": cost,
                                       "entry_price": float(order.get("average") or price),
                                       "order_id": order_id}
        state["pending_order"] = None
        _save(state)
        log.info("LIVE BUY confirmed %s filled=%.10f cost=%.2f order_id=%s", symbol, filled, cost, order_id)
        return

    if signal == "SELL" and position:
        base = symbol.split("/")[0]
        free_base = float((balance.get("free") or {}).get(base) or 0)
        amount = min(float(position["qty"]), free_base)
        amount = float(exchange.amount_to_precision(symbol, amount))
        if amount <= 0:
            log.warning("LIVE BLOCK SELL: no free %s balance to close tracked position.", base)
            return
        state["pending_order"] = {"symbol": symbol, "side": "sell", "amount": amount,
                                  "created_at": datetime.now(timezone.utc).isoformat()}
        _save(state)
        order = exchange.create_order(symbol, "market", "sell", amount)
        order_id = order.get("id")
        if order_id:
            order = exchange.fetch_order(order_id, symbol)
        filled = float(order.get("filled") or 0)
        proceeds = float(order.get("cost") or (filled * float(order.get("average") or price)))
        if order.get("status") != "closed" or filled <= 0 or filled + 1e-12 < amount:
            raise RuntimeError("Sell order is not fully closed; pending order retained for manual reconciliation.")
        entry_cost = float(position["cost"]) * (filled / float(position["qty"]))
        remaining = max(0.0, float(position["qty"]) - filled)
        if remaining > 0:
            position["qty"] = remaining
            position["cost"] = max(0.0, float(position["cost"]) - entry_cost)
        else:
            state["positions"].pop(symbol, None)
        state["pending_order"] = None
        _save(state)
        log.info("LIVE SELL confirmed %s filled=%.10f proceeds=%.2f realized_pnl=%.2f order_id=%s",
                 symbol, filled, proceeds, proceeds - entry_cost, order_id)
