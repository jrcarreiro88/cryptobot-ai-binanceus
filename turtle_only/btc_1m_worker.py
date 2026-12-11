"""Paper-only BTC 1M Pro worker with persistent ledger and hard risk caps.

No exchange order endpoint is called from this module.
"""
import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path

try:
    import btc_1m_strategy
except ModuleNotFoundError:
    from turtle_only import btc_1m_strategy

import turtle_exchange_filters

LOG = logging.getLogger("btc-1m-pro")
SYMBOL = "BTC/USD"
STATE_PATH = Path(os.getenv("BTC_1M_STATE_PATH", "/data/btc_1m_pro_paper.json"))


def _limits():
    return {
        "starting_cash": min(25.0, max(0.0, float(os.getenv("TURTLE_STARTING_CASH_USD", "25")))),
        "max_order": min(5.0, max(0.0, float(os.getenv("TURTLE_MAX_ORDER_USD", "5")))),
        "max_exposure": min(25.0, max(0.0, float(os.getenv("TURTLE_MAX_EXPOSURE_USD", "25")))),
        "max_daily_loss": min(10.0, max(0.0, float(os.getenv("TURTLE_MAX_DAILY_LOSS_USD", "10")))),
        "fee_rate": max(0.0, float(os.getenv("TURTLE_FEE_RATE", "0.001"))),
        "adx_min": max(0.0, float(os.getenv("BTC_1M_ADX_MIN", "22"))),
        "volume_factor": max(0.0, float(os.getenv("BTC_1M_VOLUME_FACTOR", "1.2"))),
        "net_take_profit": max(0.0, float(os.getenv("BTC_1M_NET_TAKE_PROFIT", "0.02"))),
    }


def _initial_state(starting_cash):
    return {
        "version": 1, "cash_usd": starting_cash, "position": None,
        "realized_pnl_usd": 0.0, "fees_paid_usd": 0.0,
        "last_candle_time": None, "daily_guard": None, "trades": [],
    }


def _load_state(starting_cash):
    try:
        state = json.loads(STATE_PATH.read_text())
    except FileNotFoundError:
        state = _initial_state(starting_cash)
    if not isinstance(state, dict) or state.get("version") != 1:
        raise RuntimeError("BTC 1M Pro paper state is invalid; refusing to trade.")
    return state


def _save_state(state):
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    temp = STATE_PATH.with_suffix(".tmp")
    temp.write_text(json.dumps(state, indent=2, sort_keys=True))
    os.replace(temp, STATE_PATH)


def _utc_day():
    return datetime.now(timezone.utc).date().isoformat()


def net_take_profit_price(position, fee_rate, target_net=0.02):
    """Price required to realize target net return after modeled entry/exit fees."""
    qty = float(position.get("qty", 0.0))
    entry_cost = float(position.get("cost_usd", 0.0))
    entry_fee = float(position.get("entry_fee_usd", 0.0))
    fee_rate = max(0.0, float(fee_rate))
    if qty <= 0 or entry_cost <= 0 or fee_rate >= 1.0:
        raise ValueError("Invalid position or fee rate for net take-profit calculation.")
    required_net_proceeds = (entry_cost + entry_fee) * (1.0 + max(0.0, float(target_net)))
    return required_net_proceeds / (qty * (1.0 - fee_rate))


def run_once(exchange):
    limits = _limits()
    now_ms = exchange.milliseconds()
    recent = exchange.fetch_ohlcv(SYMBOL, timeframe="1m", limit=500)
    utc_day_start = now_ms - (now_ms % 86_400_000)
    day_rows = exchange.fetch_ohlcv(SYMBOL, timeframe="1m", since=utc_day_start, limit=1000)
    if not day_rows:
        raise RuntimeError("Could not retrieve complete UTC-day candles for VWAP; cycle halted.")
    # Binance.US caps kline pages at 1,000 rows. Fetch the remainder of a long
    # UTC day so VWAP is not calculated from only the latest 8-16 hours.
    if len(day_rows) == 1000 and int(day_rows[-1][0]) + 60_000 < now_ms:
        remainder = exchange.fetch_ohlcv(
            SYMBOL, timeframe="1m", since=int(day_rows[-1][0]) + 60_000, limit=1000
        )
        day_rows = day_rows + (remainder or [])
    combined = {int(row[0]): row for row in recent if int(row[0]) < utc_day_start}
    combined.update({int(row[0]): row for row in day_rows})
    raw = [combined[key] for key in sorted(combined)]
    closed = [row for row in raw if int(row[0]) + 60_000 <= now_ms]
    if len(closed) < 250:
        LOG.info("BTC_1M_PRO_WAIT closed_1m_candles=%d required=250", len(closed))
        return
    market = exchange.market(SYMBOL)
    rules = turtle_exchange_filters.extract_market_rules(market)
    if rules["tick_size"] <= 0 or rules["min_notional"] <= 0:
        raise RuntimeError("BTC/USD exchange filters incomplete; paper cycle halted.")
    signal = btc_1m_strategy.evaluate(
        closed, adx_min=limits["adx_min"], volume_factor=limits["volume_factor"]
    )
    if not signal.get("ready"):
        LOG.info("BTC_1M_PRO_WAIT %s", json.dumps(signal, sort_keys=True))
        return

    state = _load_state(limits["starting_cash"])
    price = float(signal["close"])
    position = state.get("position")
    qty = float(position["qty"]) if position else 0.0
    equity = float(state.get("cash_usd", 0.0)) + qty * price
    day = _utc_day()
    guard = state.get("daily_guard")
    if not isinstance(guard, dict) or guard.get("day") != day:
        guard = {"day": day, "start_equity_usd": equity, "halted": False}
    daily_pnl = equity - float(guard["start_equity_usd"])
    if limits["max_daily_loss"] > 0 and daily_pnl <= -limits["max_daily_loss"]:
        guard["halted"] = True
        guard["halt_reason"] = "MAX_DAILY_LOSS"
    state["daily_guard"] = guard

    candle_time = int(signal["candle_time"])
    if state.get("last_candle_time") == candle_time:
        return
    state["last_candle_time"] = candle_time
    action = "NONE"

    if signal["signal"] == "BUY" and position is None and not guard.get("halted"):
        exposure = 0.0
        spend = min(limits["max_order"], limits["max_exposure"] - exposure,
                    float(state["cash_usd"]) / (1.0 + limits["fee_rate"]))
        if spend > 0:
            proposed_qty = spend / price
            checked = turtle_exchange_filters.validate_market_order(
                proposed_qty, price, market, account_filters=[]
            )
            if checked["valid"]:
                actual_qty = float(checked["quantity"])
                notional = actual_qty * price
                fee = notional * limits["fee_rate"]
                if notional >= float(rules["min_notional"]) and notional + fee <= float(state["cash_usd"]):
                    state["cash_usd"] -= notional + fee
                    state["fees_paid_usd"] += fee
                    state["position"] = {
                        "qty": actual_qty, "entry_price": price,
                        "cost_usd": notional, "entry_fee_usd": fee,
                        "entry_candle_time": candle_time,
                    }
                    action = "PAPER_BUY"
            else:
                LOG.info("BTC_1M_PRO_BUY_BLOCKED reasons=%s", ",".join(checked["reasons"]))

    elif position is not None and (
        signal["signal"] == "SELL"
        or price >= net_take_profit_price(position, limits["fee_rate"], limits["net_take_profit"])
    ):
        exit_reason = "COMBINED_STRATEGY_SELL_SIGNAL" if signal["signal"] == "SELL" else "NET_TAKE_PROFIT"
        checked = turtle_exchange_filters.validate_market_order(
            qty, price, market, account_filters=[]
        )
        if checked["valid"]:
            sell_qty = min(qty, float(checked["quantity"]))
            notional = sell_qty * price
            fee = notional * limits["fee_rate"]
            proceeds = notional - fee
            entry_cost = float(position["cost_usd"])
            entry_fee = float(position.get("entry_fee_usd", 0.0))
            net_pnl = proceeds - entry_cost - entry_fee
            state["cash_usd"] += proceeds
            state["fees_paid_usd"] += fee
            state["realized_pnl_usd"] += net_pnl
            state["trades"].append({
                "entry_price": position["entry_price"], "exit_price": price,
                "qty": sell_qty, "net_pnl_usd": net_pnl,
                "entry_candle_time": position["entry_candle_time"],
                "exit_candle_time": candle_time, "exit_reason": exit_reason,
            })
            state["trades"] = state["trades"][-200:]
            state["position"] = None
            action = "PAPER_SELL"
        else:
            LOG.warning("BTC_1M_PRO_SELL_BLOCKED reasons=%s", ",".join(checked["reasons"]))

    _save_state(state)
    qty_after = float((state.get("position") or {}).get("qty", 0.0))
    equity_after = float(state["cash_usd"]) + qty_after * price
    LOG.info(
        "BTC_1M_PRO_PAPER action=%s signal=%s price=%.2f equity=%.2f cash=%.2f "
        "exposure=%.2f daily_pnl=%.2f daily_halt=%s adx=%.2f rsi9=%.2f volume_ok=%s reason=%s",
        action, signal["signal"], price, equity_after, state["cash_usd"],
        qty_after * price, equity_after - float(guard["start_equity_usd"]),
        bool(guard.get("halted")), signal["adx"], signal["rsi9"],
        signal["volume"] > signal["volume_sma20"] * limits["volume_factor"], signal["reason"],
    )
