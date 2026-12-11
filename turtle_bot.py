import logging
import math
import os
import signal
import time
import uuid
from datetime import datetime, timezone

import ccxt

import config
from s1_filter import advance_s1_signal, new_s1_signal, rebuild_s1_filter_state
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
        if not 0 < config.RISK_PER_UNIT <= 0.01:
            raise ValueError("RISK_PER_UNIT must be positive and no greater than 1%")
        if not 0 <= config.FEE_BUFFER < 0.05:
            raise ValueError("FEE_BUFFER must be between 0 and 5%")
        if config.POLL_SECONDS < 5:
            raise ValueError("POLL_SECONDS must be at least 5 seconds")
        if (not config.DRY_RUN or config.VERIFY_ACCOUNT_READS) and (not config.API_KEY or not config.API_SECRET):
            raise RuntimeError("Account verification/live mode requires Binance.US API key and secret")
        self.exchange = ccxt.binanceus({
            "apiKey": config.API_KEY, "secret": config.API_SECRET,
            "enableRateLimit": True, "timeout": 15000,
            "options": {"defaultType": "spot"},
        })
        self.store = StateStore(config.DB_PATH, allow_initialize=(config.DRY_RUN or config.ALLOW_EMPTY_STATE))
        self.state = self.store.load()
        lots = self.state.get("lots", [])
        log.info(
            "READ_ONLY_STATE_AUDIT | db_exists=%s | lots=%d | bot_qty=%.8f | pending_order=%s | halted=%s | units_added=%s | stop_records=%s | state_keys=%s",
            os.path.exists(config.DB_PATH), len(lots),
            sum(float(x.get("qty", 0)) for x in lots),
            bool(self.state.get("pending_order")), bool(self.state.get("halted")),
            self.state.get("units_added", 0),
            [bool((x.get("protective_stop") or {}).get("order_id") or
                  (x.get("protective_stop") or {}).get("simulated")) for x in lots],
            sorted(self.state.keys())
        )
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
            usd_free = float((account.get("USD") or {}).get("free") or 0)
            btc_free = float((account.get("BTC") or {}).get("free") or 0)
            if not math.isfinite(usd_free) or not math.isfinite(btc_free) or usd_free < 0 or btc_free < 0:
                raise RuntimeError("Binance.US returned invalid USD/BTC free balances; refusing live startup")
            log.info("Binance.US private account read verified | USD_free=%s | BTC_free=%s",
                     usd_free, btc_free)
        if not config.DRY_RUN or config.VERIFY_TRADE_PERMISSIONS:
            try:
                self.verify_live_order_capabilities()
            except Exception:
                if not config.DRY_RUN:
                    raise
                log.exception("Spot trade/STOP_LOSS preflight failed; DRY_RUN remains enabled")
        if not config.DRY_RUN:
            self.reconcile_protective_stops()
        if not math.isfinite(config.DAILY_LOSS_LIMIT_USD) or config.DAILY_LOSS_LIMIT_USD <= 0:
            raise RuntimeError("DAILY_LOSS_LIMIT_USD must be positive and finite")
        if config.DRY_RUN:
            # One-time migration from the earlier fixed-$1,000 paper wallet.
            if "paper_usd" not in self.state:
                inventory = sum(float(x["qty"]) for x in self.state.get("lots", []))
                invested = sum(float(x["qty"]) * float(x["entry_price"]) for x in self.state.get("lots", []))
                self.state["paper_usd"] = max(0.0, 1000.0 - invested * (1.0 + config.FEE_BUFFER))
                self.state["paper_btc"] = inventory
            self.state.setdefault("paper_btc", sum(float(x["qty"]) for x in self.state.get("lots", [])))
            self.store.save(self.state)
        log.info("Turtle BTC initialized | symbol=%s | dry_run=%s | per_order_cap=$%.2f | position_cap=$%.2f",
                 config.SYMBOL, config.DRY_RUN, config.MAX_ORDER_USD, config.MAX_POSITION_USD)

    def candles(self):
        # One year+ of history permits reconstructing the original S1 skip filter
        # after a first deployment or state migration. Binance.US supports 1,000 bars.
        bars = self.exchange.fetch_ohlcv(config.SYMBOL, timeframe="1d", limit=1000)
        now_ms = self.exchange.milliseconds()
        closed = [b for b in bars if int(b[0]) + 86_400_000 <= now_ms]
        if len(closed) < 56:
            raise RuntimeError(f"Need 56 completed daily candles; received {len(closed)}")
        return closed

    def min_order_cost(self):
        """Read market minimum notional, including Binance market-only filters."""
        limits = self.market.get("limits") or {}
        minimum = float((limits.get("cost") or {}).get("min") or 0)
        filters = ((self.market.get("info") or {}).get("filters") or [])
        for item in filters:
            kind = item.get("filterType")
            if kind == "MIN_NOTIONAL" and item.get("applyToMarket", True):
                minimum = max(minimum, float(item.get("minNotional") or 0))
            elif kind == "NOTIONAL" and item.get("applyMinToMarket", True):
                minimum = max(minimum, float(item.get("minNotional") or 0))
        return minimum

    def amount_step(self):
        """Return the exchange amount increment used to round test quantities upward."""
        filters = ((self.market.get("info") or {}).get("filters") or [])
        for item in filters:
            if item.get("filterType") == "LOT_SIZE":
                step = float(item.get("stepSize") or 0)
                if step > 0:
                    return step
        precision = (self.market.get("precision") or {}).get("amount")
        if isinstance(precision, int) and precision >= 0:
            return 10.0 ** (-precision)
        return 0.0

    def min_order_amount(self):
        """Read the market amount minimum from CCXT and Binance lot-size filters."""
        limits = self.market.get("limits") or {}
        minimum = float((limits.get("amount") or {}).get("min") or 0)
        filters = ((self.market.get("info") or {}).get("filters") or [])
        for item in filters:
            if item.get("filterType") in ("LOT_SIZE", "MARKET_LOT_SIZE"):
                minimum = max(minimum, float(item.get("minQty") or 0))
        return minimum

    def price_tick(self):
        filters = ((self.market or {}).get("info") or {}).get("filters") or []
        for item in filters:
            if item.get("filterType") == "PRICE_FILTER":
                tick = float(item.get("tickSize") or 0)
                if tick > 0:
                    return tick
        precision = ((self.market or {}).get("precision") or {}).get("price")
        if isinstance(precision, (int, float)) and precision > 0:
            return float(precision) if isinstance(precision, float) and precision < 1 else 10.0 ** (-int(precision))
        raise RuntimeError("Unable to determine BTC/USD price tick size")

    def verify_live_order_capabilities(self):
        """Use Binance.US test-order endpoint to verify Spot TRADE permission without a fill."""
        price = float(self.exchange.fetch_ticker(config.SYMBOL)["last"])
        min_cost = self.min_order_cost()
        min_amount = self.min_order_amount()
        raw_filters = ((self.market.get("info") or {}).get("filters") or [])
        log.info("BTC/USD market preflight metadata | min_cost=%s | min_amount=%s | filters=%s",
                 min_cost, min_amount,
                 [(x.get("filterType"), x.get("minNotional"), x.get("applyToMarket"),
                   x.get("applyMinToMarket"), x.get("minQty"), x.get("stepSize"))
                  for x in raw_filters])
        stop_price = float(self.exchange.price_to_precision(config.SYMBOL, price * 0.95))
        raw_qty = max(min_amount, (min_cost * 1.02) / stop_price if min_cost else min_amount)
        step = self.amount_step()
        if step > 0:
            raw_qty = math.ceil((raw_qty - 1e-12) / step) * step
        qty = self.amount_precision(raw_qty)
        if qty <= 0 or qty * price > config.MAX_ORDER_USD + 1e-8:
            raise RuntimeError("Cannot safely preflight market and STOP_LOSS orders within MAX_ORDER_USD")
        test_id = ("turtle-perm-" + uuid.uuid4().hex[:10])[:32]
        self.exchange.create_order(config.SYMBOL, "market", "buy", qty, None,
                                   {"newClientOrderId": test_id, "test": True})
        stop_lot = {"qty": qty, "stop_price": stop_price}
        stop_id = ("turtle-stoptest-" + uuid.uuid4().hex[:8])[:32]
        self.exchange.create_order(config.SYMBOL, "STOP_LOSS", "sell", qty, None,
                                   self._stop_params(stop_lot, stop_id, test=True))
        log.info("Binance.US Spot trade and STOP_LOSS test orders accepted; no live orders submitted")

    def ensure_quote_funds(self, required_usd, price):
        """Raise only the USD shortfall by selling a capped amount of unallocated BTC."""
        if config.DRY_RUN:
            return self.balances()["USD"]
        balances = self.balances()
        target = float(required_usd) + config.MIN_QUOTE_RESERVE
        shortage = max(0.0, target - balances["USD"])
        if shortage <= 0:
            return balances["USD"]
        # Existing bot lots are never treated as conversion inventory.
        unmanaged_btc = max(0.0, balances["BTC"] - self.bot_qty())
        gross_needed = shortage / max(1.0 - config.FEE_BUFFER, 1e-9)
        conversion_notional = min(gross_needed, config.MAX_ORDER_USD)
        qty = self.amount_precision(min(unmanaged_btc, conversion_notional / price))
        if qty <= 0 or qty > unmanaged_btc + 1e-12 or qty * price > config.MAX_ORDER_USD + 1e-8:
            log.warning("USD funding skipped: insufficient unallocated BTC within the $%.2f conversion cap",
                        config.MAX_ORDER_USD)
            return balances["USD"]
        min_cost = self.min_order_cost()
        min_amount = self.min_order_amount()
        if qty < min_amount or qty * price < min_cost:
            log.warning("USD funding skipped: BTC conversion is below exchange minimum")
            return balances["USD"]
        # Validate the exact conversion on the exchange test endpoint first.
        test_id = ("turtle-fundtest-" + uuid.uuid4().hex[:8])[:32]
        self.exchange.create_order(config.SYMBOL, "market", "sell", qty, None,
                                   {"newClientOrderId": test_id, "test": True})
        order = self.place_market("sell", qty, "fundusd")
        filled, average = self.confirmed_fill(order, qty)
        if filled + 1e-12 < qty * 0.999:
            self.state["halted"] = True
            self.store.save(self.state)
            raise RuntimeError("BTC-to-USD conversion was partial; bot halted for reconciliation")
        self.state["pending_order"] = None
        self.store.save(self.state)
        after = self.balances()["USD"]
        log.info("BTC converted to USD for bot funding | sold=%.8f BTC | avg=$%.2f | USD_free=$%.2f",
                 filled, average, after)
        return after

    def balances(self):
        # Paper-wallet funds are persisted and reconciled against every simulated fill.
        if config.DRY_RUN:
            return {
                "USD": max(0.0, float(self.state.get("paper_usd", 1000.0))),
                "BTC": max(0.0, float(self.state.get("paper_btc", 0.0))),
            }
        b = self.exchange.fetch_balance()
        return {"USD": float((b.get("USD") or {}).get("free", 0)),
                "BTC": float((b.get("BTC") or {}).get("free", 0))}

    def _apply_paper_fill(self, side, filled, average):
        if not config.DRY_RUN:
            return
        usd = float(self.state.get("paper_usd", 1000.0))
        btc = float(self.state.get("paper_btc", 0.0))
        gross = filled * average
        fee = gross * config.FEE_BUFFER
        if side == "buy":
            total = gross + fee
            if total > usd + 1e-8:
                raise RuntimeError("Paper wallet does not have enough USD for the simulated fill")
            usd -= total
            btc += filled
        elif side == "sell":
            if filled > btc + 1e-8:
                raise RuntimeError("Paper wallet does not have enough BTC for the simulated sell")
            btc = max(0.0, btc - filled)
            usd += gross - fee
        else:
            raise ValueError("Unsupported paper fill side")
        self.state["paper_usd"] = usd
        self.state["paper_btc"] = btc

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
            # Hard safety boundary: no exchange.create_order call in paper mode.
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
        except Exception as submit_error:
            # A network timeout may occur after the matching engine accepted the
            # order. Query by the exact persisted client ID before declaring it
            # unknown; never submit a second order as a retry.
            try:
                order = self.exchange.fetch_order(
                    None, config.SYMBOL, {"origClientOrderId": client_id}
                )
            except Exception:
                self.state["halted"] = True
                self.store.save(self.state)
                log.exception("Order outcome and client-ID lookup are uncertain; halted without retry")
                raise submit_error
            if not order or not order.get("id"):
                self.state["halted"] = True
                self.store.save(self.state)
                raise RuntimeError(
                    "Order not found by client ID after uncertain submission; pending intent retained"
                ) from submit_error
            log.warning("Recovered exchange order by client ID after submit exception | order_id=%s",
                        order.get("id"))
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

    def _stop_params(self, lot, client_id, test=False):
        stop_price = float(self.exchange.price_to_precision(config.SYMBOL, float(lot["stop_price"])))
        if not math.isfinite(stop_price) or stop_price <= 0:
            raise RuntimeError("Protective stop price is invalid")
        params = {"stopPrice": stop_price, "newClientOrderId": client_id}
        if test:
            params["test"] = True
        return params

    def _protective_stop_id(self, lot):
        stop = lot.get("protective_stop") or {}
        return stop.get("order_id"), stop.get("client_order_id")

    def preflight_protective_stop(self, lot):
        """Test the exact planned stop before a live entry; never submit a live order here."""
        if config.DRY_RUN:
            return
        qty = self.amount_precision(float(lot["qty"]))
        stop_price = float(self.exchange.price_to_precision(config.SYMBOL, float(lot["stop_price"])))
        last = float(self.exchange.fetch_ticker(config.SYMBOL)["last"])
        if qty <= 0 or stop_price <= 0 or stop_price >= last:
            raise RuntimeError("Planned protective stop quantity/price is invalid or not below market")
        test_id = ("turtle-prestop-" + uuid.uuid4().hex[:10])[:32]
        self.exchange.create_order(
            config.SYMBOL, "STOP_LOSS", "sell", qty, None,
            self._stop_params({"qty": qty, "stop_price": stop_price}, test_id, test=True)
        )
        log.info("Planned STOP_LOSS preflight accepted | qty=%.8f | stop=$%.2f",
                 qty, stop_price)

    def ensure_protective_stop(self, lot):
        """Validate a Binance.US STOP_LOSS order, then place and persist the live stop."""
        if config.DRY_RUN:
            lot["protective_stop"] = {"simulated": True, "stop_price": float(lot["stop_price"])}
            self.store.save(self.state)
            return
        qty = self.amount_precision(float(lot["qty"]))
        stop_price = float(self.exchange.price_to_precision(config.SYMBOL, float(lot["stop_price"])))
        last = float(self.exchange.fetch_ticker(config.SYMBOL)["last"])
        if qty <= 0 or stop_price <= 0 or stop_price >= last:
            raise RuntimeError("Protective stop quantity/price is invalid or not below market")
        test_id = ("turtle-st-" + uuid.uuid4().hex[:12])[:32]
        live_id = ("turtle-sl-" + uuid.uuid4().hex[:12])[:32]
        # Binance.US /order/test validates the exact STOP_LOSS parameters without
        # entering the matching engine. Only then is the real protective order sent.
        self.exchange.create_order(
            config.SYMBOL, "STOP_LOSS", "sell", qty, None,
            self._stop_params(lot, test_id, test=True)
        )
        lot["protective_stop"] = {
            "client_order_id": live_id, "order_id": None,
            "quantity": qty, "stop_price": stop_price, "status": "submitting"
        }
        self.store.save(self.state)
        try:
            order = self.exchange.create_order(
                config.SYMBOL, "STOP_LOSS", "sell", qty, None,
                self._stop_params(lot, live_id)
            )
        except Exception as submit_error:
            try:
                order = self.exchange.fetch_order(None, config.SYMBOL,
                                                  {"origClientOrderId": live_id})
            except Exception:
                self.state["halted"] = True
                self.store.save(self.state)
                raise RuntimeError("Protective stop outcome is unknown; bot halted") from submit_error
            if not order or not order.get("id"):
                self.state["halted"] = True
                self.store.save(self.state)
                raise RuntimeError("Protective stop not found after uncertain submission; bot halted") from submit_error
        if not order or not order.get("id") or order.get("status") not in (None, "open", "new"):
            self.state["halted"] = True
            self.store.save(self.state)
            raise RuntimeError("Binance.US did not confirm an open protective stop; bot halted")
        lot["protective_stop"]["order_id"] = str(order["id"])
        lot["protective_stop"]["status"] = "open"
        self.store.save(self.state)
        log.info("Exchange-hosted STOP_LOSS confirmed | order_id=%s | qty=%.8f | stop=$%.2f",
                 order["id"], qty, stop_price)

    def reconcile_protective_stops(self):
        """On restart, verify every bot-owned lot is covered by its persisted exchange stop."""
        if config.DRY_RUN:
            return
        for lot in self.state.get("lots", []):
            stop = lot.get("protective_stop") or {}
            client_id = stop.get("client_order_id")
            order_id = stop.get("order_id")
            if not client_id and not order_id:
                self.state["halted"] = True
                self.store.save(self.state)
                raise RuntimeError("Existing bot lot has no persisted exchange stop; live trading halted")
            try:
                order = self.exchange.fetch_order(order_id, config.SYMBOL,
                    ({"origClientOrderId": client_id} if client_id else {}))
            except Exception as exc:
                self.state["halted"] = True
                self.store.save(self.state)
                raise RuntimeError("Cannot reconcile protective stop after restart; live trading halted") from exc
            if not order or order.get("status") != "open":
                self.state["halted"] = True
                self.store.save(self.state)
                raise RuntimeError("Protective stop is not open; manual reconciliation required")
            remaining = float(order.get("remaining") if order.get("remaining") is not None
                              else order.get("amount") or 0)
            if remaining + 1e-10 < float(lot["qty"]):
                self.state["halted"] = True
                self.store.save(self.state)
                raise RuntimeError("Protective stop quantity does not cover the persisted lot")
            lot["protective_stop"]["order_id"] = str(order.get("id") or order_id)
            lot["protective_stop"]["status"] = "open"
        self.store.save(self.state)

    def cancel_protective_stops(self, lots):
        if config.DRY_RUN:
            return
        canceled_lots = []
        try:
            for lot in lots:
                order_id, client_id = self._protective_stop_id(lot)
                if not order_id and not client_id:
                    raise RuntimeError("Refusing market exit: lot has no known protective stop")
                self.exchange.cancel_order(order_id, config.SYMBOL,
                    ({"origClientOrderId": client_id} if client_id else {}))
                current = self.exchange.fetch_order(order_id, config.SYMBOL,
                    ({"origClientOrderId": client_id} if client_id else {}))
                if not current or current.get("status") != "canceled":
                    raise RuntimeError("Protective stop may have triggered; refusing duplicate market sell")
                lot["protective_stop"] = None
                canceled_lots.append(lot)
                self.store.save(self.state)
        except Exception as exc:
            # If a later cancellation fails, restore protection on lots whose
            # stops were already confirmed canceled before halting the worker.
            for canceled_lot in canceled_lots:
                try:
                    self.ensure_protective_stop(canceled_lot)
                except Exception:
                    log.exception("Could not restore a previously canceled protective stop")
            self.state["halted"] = True
            self.store.save(self.state)
            raise RuntimeError("Protective-stop cancellation sequence failed; bot halted without market exit") from exc

    def close_lots(self, lots, tag, price):
        qty = sum(float(x["qty"]) for x in lots)
        if qty <= 0:
            return
        if not config.DRY_RUN:
            # Check the exact exit quantity while the existing exchange stops
            # are still active. A failed test must not create an unprotected gap.
            test_id = ("turtle-exittest-" + uuid.uuid4().hex[:10])[:32]
            self.exchange.create_order(config.SYMBOL, "market", "sell", self.amount_precision(qty), None,
                                       {"newClientOrderId": test_id, "test": True})
        self.cancel_protective_stops(lots)
        order = self.place_market("sell", qty, tag)
        filled, avg = self.confirmed_fill(order, qty)
        self._apply_paper_fill("sell", filled, avg)
        ratio = min(1.0, filled / qty)
        pnl = 0.0
        for lot in lots:
            sold = float(lot["qty"]) * ratio
            pnl += (avg - float(lot["entry_price"])) * sold
            lot["qty"] = float(lot["qty"]) - sold
        self.state["lots"] = [x for x in self.state["lots"] if float(x["qty"]) > 1e-12]
        # A market exit can be partially filled. Any residual live position
        # must receive a fresh exchange stop because the original was canceled.
        self.store.save(self.state)
        if not config.DRY_RUN:
            for remaining_lot in self.state["lots"]:
                if not remaining_lot.get("protective_stop"):
                    self.ensure_protective_stop(remaining_lot)
        self.state["campaign_pnl"] = float(self.state.get("campaign_pnl", 0.0)) + pnl
        if not self.state["lots"]:
            campaign_pnl = float(self.state.get("campaign_pnl", 0.0))
            self.state["last_closed_trade_pnl"] = campaign_pnl
            self.state["campaign_pnl"] = 0.0
            self.state["campaign_system"] = None
            self.state["units_added"] = 0
        self.state["pending_order"] = None
        self.store.save(self.state)
        log.info("Closed %s; gross realized PnL approximately $%.4f", tag, pnl)

    def check_daily_loss(self, price):
        """Persist a UTC-day equity baseline and block new entries at the hard loss cap."""
        if config.DRY_RUN:
            return True
        account = self.exchange.fetch_balance()
        total = account.get("total") or {}
        usd = float(total.get("USD") or 0)
        btc = float(total.get("BTC") or 0)
        equity = usd + btc * float(price)
        if not math.isfinite(equity) or equity <= 0:
            raise RuntimeError("Cannot verify live account equity; refusing new orders")
        day = datetime.now(timezone.utc).date().isoformat()
        baseline_day = self.state.get("daily_loss_day")
        baseline = self.state.get("daily_start_equity_usd")
        if baseline_day != day:
            self.state["daily_loss_day"] = day
            self.state["daily_start_equity_usd"] = equity
            self.state["daily_loss_halted_day"] = None
            self.store.save(self.state)
            log.info("Daily loss baseline initialized | UTC=%s | equity=$%.2f | hard_limit=$%.2f",
                     day, equity, config.DAILY_LOSS_LIMIT_USD)
            return True
        try:
            baseline = float(baseline)
        except (TypeError, ValueError) as exc:
            raise RuntimeError("Daily equity baseline is missing/corrupt; refusing new orders") from exc
        if not math.isfinite(baseline) or baseline <= 0:
            raise RuntimeError("Daily equity baseline is invalid; refusing new orders")
        loss = baseline - equity
        if loss >= config.DAILY_LOSS_LIMIT_USD:
            self.state["daily_loss_halted_day"] = day
            self.store.save(self.state)
            log.error("DAILY LOSS LIMIT reached | loss=$%.2f | limit=$%.2f | new entries blocked",
                      loss, config.DAILY_LOSS_LIMIT_USD)
            return False
        if self.state.get("daily_loss_halted_day") == day:
            log.error("Daily loss halt remains active for UTC day %s", day)
            return False
        return True

    def run_once(self):
        if self.state.get("halted"):
            raise RuntimeError("Bot state is HALTED; refusing further order activity")
        candles = self.candles()
        levels = breakout_levels(candles)
        n = float(levels["n"])
        if not math.isfinite(n) or n <= 0:
            raise RuntimeError("Invalid ATR/N value")
        price = float(self.exchange.fetch_ticker(config.SYMBOL)["last"])
        if not math.isfinite(price) or price <= 0 or levels["n"] <= 0:
            raise RuntimeError("Invalid ticker or ATR value")
        tick = self.price_tick()
        # Preserve the original Turtle breakout comparison; only the S1
        # long-entry level is overridden by the configured fixed price.
        s1_trigger_price = float(self.exchange.price_to_precision(
            config.SYMBOL, config.S1_LONG_TRIGGER_USD + tick
        ))
        s1_long_trigger = price >= s1_trigger_price
        now_ms = self.exchange.milliseconds()
        today = datetime.fromtimestamp(now_ms / 1000, tz=timezone.utc).date().isoformat()
        latest_closed_day = datetime.fromtimestamp(candles[-1][0] / 1000, tz=timezone.utc).date().isoformat()

        # Migrate old state and rebuild the exact prior S1 breakout result once.
        if int(self.state.get("s1_filter_version", 0)) != 1:
            rebuilt = rebuild_s1_filter_state(candles, tick)
            self.state.update(rebuilt)
            log.info("S1 filter migrated | prior_winner=%s | active_virtual_signal=%s | last_signal_day=%s",
                     self.state.get("last_s1_breakout_winner"),
                     bool(self.state.get("s1_virtual_signal")),
                     self.state.get("last_s1_signal_day"))

        # A breakout is evaluated even when it was skipped; this is essential to
        # the original rule because the skipped signal becomes the next reference.
        virtual = self.state.get("s1_virtual_signal")
        if virtual:
            virtual, result = advance_s1_signal(virtual, candles, price, levels["s1_exit"], levels["s1_exit_high"])
            self.state["s1_virtual_signal"] = virtual
            if result is not None:
                self.state["last_s1_breakout_winner"] = bool(result)
                log.info("S1 previous breakout resolved | winner=%s", bool(result))

        if self.state.get("last_processed_bar") != latest_closed_day:
            self.state["last_processed_bar"] = latest_closed_day

        self.store.save(self.state)
        log.info(
            "Cycle OK | symbol=%s | timeframe=1d | completed_candles=%d | latest_closed_utc=%s | price=$%.2f | fixed_S1_buy_trigger=$%.2f | S1_channel_entry=$%.2f | S2_entry=$%.2f | dry_run=%s",
            config.SYMBOL, len(candles), latest_closed_day, price, s1_trigger_price, levels["s1_entry"],
            levels["s2_entry"], config.DRY_RUN
        )

        lots = self.state["lots"]
        if lots:
            exits = [levels["s1_exit"] if x["system"] == 1 else levels["s2_exit"] for x in lots]
            if price <= max(exits):
                self.close_lots(lots, "channel-exit", price)
                return
            campaign_stop = max(float(x["stop_price"]) for x in lots)
            if price <= campaign_stop:
                self.close_lots(lots, "2N-stop", price)
                return

        if not self.check_daily_loss(price):
            return

        lots = self.state["lots"]
        if int(self.state.get("units_added", len(lots))) >= config.MAX_UNITS:
            return
        if self.bot_notional(price) >= config.MAX_POSITION_USD:
            return

        system = None
        s2_trigger_price = float(self.exchange.price_to_precision(config.SYMBOL, levels["s2_entry"] + tick))
        s1_short_trigger_price = float(self.exchange.price_to_precision(config.SYMBOL, levels["s1_short_entry"] - tick)) if "s1_short_entry" in levels else None
        s2_trigger = price >= s2_trigger_price

        if not lots:
            # Only one S1 signal per UTC day; an active virtual signal prevents
            # repeat entries from the same breakout while it is unresolved.
            can_start_s1 = (
                (s1_long_trigger or (s1_short_trigger_price is not None and price <= s1_short_trigger_price))
                and self.state.get("s1_virtual_signal") is None
                and self.state.get("last_s1_signal_day") != today
            )
            if can_start_s1:
                direction = "long" if s1_long_trigger else "short"
                entry_price = max(price, s1_trigger_price) if direction == "long" else min(price, s1_short_trigger_price)
                self.state["s1_virtual_signal"] = new_s1_signal(today, entry_price, levels["n"], direction)
                self.state["last_s1_signal_day"] = today
                prior_winner = self.state.get("last_s1_breakout_winner") is True
                self.store.save(self.state)
                if direction == "short":
                    log.info("S1 short breakout tracked for original skip filter; spot worker does not short")
                elif prior_winner:
                    log.info("S1 breakout skipped: previous 20-day breakout was a winner")
                else:
                    system = 1

            # System 2 is the independent 55-day breakout/failsafe and is never
            # suppressed by the previous S1 outcome.
            if system is None and s2_trigger and self.state.get("last_s2_signal_day") != today:
                system = 2
                self.state["last_s2_signal_day"] = today
                self.store.save(self.state)

            if system is None:
                return
            unit_index = 1
        else:
            system = int(lots[0]["system"])
            if price < float(lots[-1]["entry_price"]) + 0.5 * n:
                return
            unit_index = int(self.state.get("units_added", len(lots))) + 1

        equity = self.equity_usd(price)
        risk_budget = equity * config.RISK_PER_UNIT
        notional = risk_budget / max(n / price, 1e-9)
        notional = min(notional, config.MAX_ORDER_USD,
                       config.MAX_POSITION_USD - self.bot_notional(price))
        if notional <= 0:
            return
        quote_free = self.ensure_quote_funds(notional, price)
        notional = min(notional, max(0.0, quote_free - config.MIN_QUOTE_RESERVE))
        notional *= 1.0 - config.FEE_BUFFER
        if notional <= 0:
            return
        qty = self.amount_precision(notional / price)
        if qty <= 0:
            return
        min_cost = self.min_order_cost()
        min_amount = self.min_order_amount()
        if qty < min_amount or qty * price < min_cost:
            log.info("Signal skipped: below exchange minimum (qty=%s, notional=$%.4f)", qty, qty * price)
            return

        # Test the planned 2N protection for this exact size before buying.
        # The actual filled size/average is tested again before the live stop is sent.
        self.preflight_protective_stop({"qty": qty, "stop_price": price - 2.0 * n})
        order = self.place_market("buy", qty, f"s{system}u{unit_index}")
        filled, avg = self.confirmed_fill(order, qty)
        self._apply_paper_fill("buy", filled, avg)
        new_stop = avg - 2.0 * n
        # Each entry keeps its own 2N stop. This avoids cancel/replace gaps and
        # prevents a later add-on from silently moving an earlier lot's stop.
        new_lot = {
            "qty": filled, "entry_price": avg, "stop_price": new_stop,
            "system": system, "entry_day": today, "order_id": str(order.get("id")),
            "protective_stop": None
        }
        self.state["lots"].append(new_lot)
        self.state["units_added"] = int(self.state.get("units_added", 0)) + 1
        self.state["campaign_system"] = system
        self.state["pending_order"] = None
        self.store.save(self.state)
        try:
            self.ensure_protective_stop(new_lot)
        except Exception:
            self.state["halted"] = True
            self.store.save(self.state)
            raise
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
