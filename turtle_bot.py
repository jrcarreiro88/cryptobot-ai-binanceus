import logging
import math
import os
import signal
import time
import uuid
from datetime import datetime, timezone

import ccxt

import config
from state import StateStore
from strategy import breakout_levels

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("turtle-btc")
STOP = False

def stop_handler(*_):
    global STOP
    STOP = True

signal.signal(signal.SIGTERM, stop_handler)
signal.signal(signal.SIGINT, stop_handler)

class TurtleBot:
    """Long-only Turtle worker. All decisions use completed UTC daily candles."""

    def __init__(self):
        if not 1 <= config.MAX_UNITS <= 4:
            raise ValueError("MAX_UNITS must be between 1 and 4")
        if config.MAX_ORDER_USD <= 0 or config.MAX_POSITION_USD <= 0:
            raise ValueError("Order and position caps must be positive")
        if (not config.DRY_RUN or config.VERIFY_ACCOUNT_READS) and (not config.API_KEY or not config.API_SECRET):
            raise RuntimeError("Account verification/live mode requires Binance.US API key and secret")
        self.exchange = ccxt.binanceus({
            "apiKey": config.API_KEY, "secret": config.API_SECRET,
            "enableRateLimit": True, "timeout": 15000,
            "options": {"defaultType": "spot"},
        })
        self.store = StateStore(config.DB_PATH, allow_initialize=(config.DRY_RUN or config.ALLOW_EMPTY_STATE))
        self.state = self.store.load()
        self.market = None

    def initialize(self):
        self.exchange.load_markets()
        if config.SYMBOL not in self.exchange.markets:
            raise RuntimeError(f"{config.SYMBOL} is unavailable on Binance.US for this account/region")
        self.market = self.exchange.market(config.SYMBOL)
        if not self.market.get("spot"):
            raise RuntimeError("Only spot markets are supported")
        if self.state.get("pending_order"):
            self.state["halted"] = True
            self.store.save(self.state)
            raise RuntimeError("Unreconciled pending order exists; bot halted to prevent duplicate execution")
        if self.state.get("halted"):
            raise RuntimeError("Bot state is HALTED; manual reconciliation is required")
        if (not config.DRY_RUN or config.VERIFY_ACCOUNT_READS):
            account = self.exchange.fetch_balance()
            if not account:
                raise RuntimeError("Could not verify Binance.US account balance")
            log.info("Binance.US private account read verified | USD_free=%s | BTC_free=%s",
                     (account.get("USD") or {}).get("free", 0),
                     (account.get("BTC") or {}).get("free", 0))
        log.info("Turtle BTC initialized | symbol=%s | dry_run=%s | per_order_cap=$%.2f | position_cap=$%.2f",
                 config.SYMBOL, config.DRY_RUN, config.MAX_ORDER_USD, config.MAX_POSITION_USD)

    def candles(self):
        bars = self.exchange.fetch_ohlcv(config.SYMBOL, timeframe="1d", limit=80)
        now_ms = self.exchange.milliseconds()
        closed = [b for b in bars if int(b[0]) + 86_400_000 <= now_ms]
        if len(closed) < 56:
            raise RuntimeError(f"Need 56 completed daily candles; received {len(closed)}")
        return closed

    def balances(self):
        # Paper trading must use its own virtual wallet, never the live account balance.
        # VERIFY_ACCOUNT_READS is only for the separate startup connectivity check.
        if config.DRY_RUN:
            return {"USD": 1000.0, "BTC": 0.0}
        b = self.exchange.fetch_balance()
        return {"USD": float((b.get("USD") or {}).get("free", 0)),
                "BTC": float((b.get("BTC") or {}).get("free", 0))}

    def equity_usd(self, price):
        b = self.balances()
        return b["USD"] + b["BTC"] * price

    def bot_qty(self):
        return sum(float(x["qty"]) for x in self.state["lots"])

    def bot_notional(self, price):
        return self.bot_qty() * price

    def amount_precision(self, qty):
        return float(self.exchange.amount_to_precision(config.SYMBOL, qty))

    def place_market(self, side, qty, tag):
        qty = self.amount_precision(qty)
        if qty <= 0:
            raise RuntimeError("Calculated order quantity rounds to zero")
        client_id = ("turtle" + tag + uuid.uuid4().hex[:16])[:32]
        if config.DRY_RUN:
            price = float(self.exchange.fetch_ticker(config.SYMBOL)["last"])
            log.warning("DRY RUN: %s %.8f %s approx $%.2f", side, qty, config.SYMBOL, qty * price)
            return {"id": "dry-" + client_id, "average": price, "filled": qty}

        # Persist intent before sending. An interrupted/unknown order blocks restart.
        self.state["pending_order"] = {
            "client_order_id": client_id, "side": side, "quantity": qty,
            "tag": tag, "created_at": datetime.now(timezone.utc).isoformat()
        }
        self.store.save(self.state)
        try:
            order = self.exchange.create_order(config.SYMBOL, "market", side, qty, None,
                                               {"newClientOrderId": client_id})
        except Exception:
            self.state["halted"] = True
            self.store.save(self.state)
            log.exception("Order outcome uncertain; halted to prevent duplicate execution")
            raise
        if not order or not order.get("id"):
            self.state["halted"] = True
            self.store.save(self.state)
            raise RuntimeError("Exchange returned no order ID; bot halted")
        return order

    def confirmed_fill(self, order, expected_qty):
        filled_raw = order.get("filled")
        average_raw = order.get("average")
        if filled_raw is None or float(filled_raw) <= 0:
            self.state["halted"] = True
            self.store.save(self.state)
            raise RuntimeError("Exchange order has no confirmed positive fill; manual reconciliation required")
        filled = float(filled_raw)
        if average_raw is None or float(average_raw) <= 0:
            cost = order.get("cost")
            if cost is None or float(cost) <= 0:
                self.state["halted"] = True
                self.store.save(self.state)
                raise RuntimeError("Exchange order has no confirmed average fill price; manual reconciliation required")
            average = float(cost) / filled
        else:
            average = float(average_raw)
        status = order.get("status")
        if status not in (None, "closed", "canceled"):
            self.state["halted"] = True
            self.store.save(self.state)
            raise RuntimeError("Order status is not terminal; manual reconciliation required: " + str(status))
        if filled > expected_qty * 1.000001:
            self.state["halted"] = True
            self.store.save(self.state)
            raise RuntimeError("Exchange reported a fill larger than requested; manual reconciliation required")
        return filled, average
    def close_lots(self, lots, tag, price):
        qty = sum(float(x["qty"]) for x in lots)
        if qty <= 0:
            return
        order = self.place_market("sell", qty, tag)
        filled, avg = self.confirmed_fill(order, qty)
        ratio = min(1.0, filled / qty)
        pnl = 0.0
        for lot in lots:
            sold = float(lot["qty"]) * ratio
            pnl += (avg - float(lot["entry_price"])) * sold
            lot["qty"] = float(lot["qty"]) - sold
        self.state["lots"] = [x for x in self.state["lots"] if float(x["qty"]) > 1e-12]
        self.state["campaign_pnl"] = float(self.state.get("campaign_pnl", 0.0)) + pnl
        if not self.state["lots"]:
            campaign_pnl = float(self.state.get("campaign_pnl", 0.0))
            if self.state.get("campaign_system") == 1:
                self.state["skip_next_s1"] = campaign_pnl > 0
            self.state["last_closed_trade_pnl"] = campaign_pnl
            self.state["campaign_pnl"] = 0.0
            self.state["campaign_system"] = None
            self.state["units_added"] = 0
        self.state["pending_order"] = None
        self.store.save(self.state)
        log.info("Closed %s; gross realized PnL approximately $%.4f", tag, pnl)

    def run_once(self):
        candles = self.candles()
        levels = breakout_levels(candles)
        price = float(self.exchange.fetch_ticker(config.SYMBOL)["last"])
        if not math.isfinite(price) or price <= 0 or levels["n"] <= 0:
            raise RuntimeError("Invalid ticker or ATR value")
        n = levels["n"]
        today = datetime.fromtimestamp(candles[-1][0] / 1000, tz=timezone.utc).date().isoformat()
        if self.state.get("last_processed_bar") != today:
            self.state["last_processed_bar"] = today
            self.store.save(self.state)

        log.info(
            "Cycle OK | symbol=%s | timeframe=1d | completed_candles=%d | latest_closed_utc=%s | price=$%.2f | S1_entry=$%.2f | S2_entry=$%.2f | dry_run=%s",
            config.SYMBOL, len(candles), today, price, levels["s1_entry"],
            levels["s2_entry"], config.DRY_RUN
        )

        lots = self.state["lots"]
        if lots:
            exits = [levels["s1_exit"] if x["system"] == 1 else levels["s2_exit"] for x in lots]
            if price <= max(exits):
                self.close_lots(lots, "channel-exit", price)
                return
            # Each 0.5N add raises the stop for every unit; all units exit together.
            campaign_stop = max(float(x["stop_price"]) for x in lots)
            if price <= campaign_stop:
                self.close_lots(lots, "2N-stop", price)
                return

        lots = self.state["lots"]
        if int(self.state.get("units_added", len(lots))) >= config.MAX_UNITS:
            return
        if self.bot_notional(price) >= config.MAX_POSITION_USD:
            return

        skip_s1 = bool(self.state.get("skip_next_s1"))
        s1_trigger = price >= levels["s1_entry"] and not skip_s1
        s2_trigger = price >= levels["s2_entry"]
        if not lots:
            if s1_trigger:
                system = 1
            elif s2_trigger:
                system = 2
            else:
                return
            unit_index = 1
        else:
            system = int(lots[0]["system"])
            if price < float(lots[-1]["entry_price"]) + 0.5 * n:
                return
            unit_index = int(self.state.get("units_added", len(lots))) + 1

        equity = self.equity_usd(price)
        risk_budget = equity * config.RISK_PER_UNIT
        # One N of adverse movement is about 1% of equity; a 2N stop is about 2%.
        notional = risk_budget / max(n / price, 1e-9)
        notional = min(notional, config.MAX_ORDER_USD,
                       config.MAX_POSITION_USD - self.bot_notional(price))
        notional = min(notional, max(0.0, self.balances()["USD"] - config.MIN_QUOTE_RESERVE))
        notional *= 1.0 - config.FEE_BUFFER
        if notional <= 0:
            return
        qty = self.amount_precision(notional / price)
        if qty <= 0:
            return
        limits = self.market.get("limits") or {}
        min_cost = float((limits.get("cost") or {}).get("min") or 0)
        min_amount = float((limits.get("amount") or {}).get("min") or 0)
        if qty < min_amount or qty * price < min_cost:
            log.info("Signal skipped: below exchange minimum (qty=%s, notional=$%.4f)", qty, qty * price)
            return

        order = self.place_market("buy", qty, f"s{system}u{unit_index}")
        filled, avg = self.confirmed_fill(order, qty)
        new_stop = avg - 2.0 * n
        for existing_lot in self.state["lots"]:
            existing_lot["stop_price"] = new_stop
        self.state["lots"].append({
            "qty": filled, "entry_price": avg, "stop_price": new_stop,
            "system": system, "entry_day": today, "order_id": str(order.get("id"))
        })
        self.state["units_added"] = int(self.state.get("units_added", 0)) + 1
        self.state["campaign_system"] = system
        if system == 2:
            self.state["skip_next_s1"] = False
        self.state["pending_order"] = None
        self.store.save(self.state)
        log.info("BUY S%d unit %d | qty=%.8f | avg=$%.2f | N=$%.2f | campaign stop=$%.2f",
                 system, unit_index, filled, avg, n, new_stop)

    def run_forever(self):
        self.initialize()
        while not STOP:
            try:
                self.run_once()
            except Exception:
                log.exception("Cycle failed; no blind order retry will be attempted")
            for _ in range(max(1, config.POLL_SECONDS)):
                if STOP:
                    break
                time.sleep(1)

if __name__ == "__main__":
    TurtleBot().run_forever()
