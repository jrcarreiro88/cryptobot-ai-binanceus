"""Deterministic PAPER broker backed by the worker's existing live_state SQLite row.

All exchange mutations are simulated locally. Public market data is delegated to
a read-only Binance.US client; no authenticated trade request is made here.
"""
from __future__ import annotations

import copy
import json
import sqlite3
import time
from decimal import Decimal, ROUND_DOWN, ROUND_UP
from threading import RLock
from typing import Any, Callable


class PaperAPIError(RuntimeError):
    def __init__(self, status_code: int, payload: Any):
        super().__init__(f"PAPER API HTTP {status_code}: {payload}")
        self.status_code = status_code
        self.payload = payload


def _decimal(value: Any) -> Decimal:
    return Decimal(str(value))


def _floor_step(value: Decimal, step: Decimal) -> Decimal:
    if step <= 0:
        raise ValueError("step must be positive")
    return (value / step).to_integral_value(rounding=ROUND_DOWN) * step


def _ceil_step(value: Decimal, step: Decimal) -> Decimal:
    if step <= 0:
        raise ValueError("step must be positive")
    return (value / step).to_integral_value(rounding=ROUND_UP) * step


class PaperSimBroker:
    """Binance.US-shaped Spot broker whose balances/orders persist in live_state."""

    def __init__(
        self,
        db_conn: sqlite3.Connection,
        market_client: Any,
        initial_cash: Decimal = Decimal("20.00"),
        fee_rate: Decimal = Decimal("0.001"),
    ):
        self.db = db_conn
        self.market = market_client
        self.rules: dict[str, Any] | None = None
        self.initial_cash = _decimal(initial_cash)
        self.fee_rate = _decimal(fee_rate)
        if self.initial_cash <= 0:
            raise ValueError("initial_cash must be positive")
        if self.fee_rate < 0 or self.fee_rate >= 1:
            raise ValueError("fee_rate must be between 0 and 1")
        self._lock = RLock()
        self._ensure_ledger()

    def _load_root_state(self) -> dict[str, Any]:
        row = self.db.execute("SELECT payload FROM live_state WHERE id=1").fetchone()
        if not row:
            raise RuntimeError("live_state row id=1 is missing; initialize the worker database first")
        try:
            root = json.loads(row[0])
        except (TypeError, json.JSONDecodeError) as exc:
            raise RuntimeError("live_state.payload is not valid JSON") from exc
        if not isinstance(root, dict):
            raise RuntimeError("live_state.payload must contain a JSON object")
        return root

    def _default_ledger(self) -> dict[str, Any]:
        return {
            "cash_usd": format(self.initial_cash, "f"),
            "asset_btc": "0",
            "next_order_id": 1,
            "next_list_id": 1,
            "next_trade_id": 1,
            "created_at_ms": int(time.time() * 1000),
            "orders": {},
            "oco_groups": {},
        }

    def _ensure_ledger(self) -> None:
        with self._lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                root = self._load_root_state()
                ledger = root.get("paper_ledger")
                if not isinstance(ledger, dict):
                    ledger = self._default_ledger()
                else:
                    defaults = self._default_ledger()
                    for key, value in defaults.items():
                        ledger.setdefault(key, value)
                root["paper_ledger"] = ledger
                self.db.execute(
                    "UPDATE live_state SET payload=? WHERE id=1",
                    (json.dumps(root, separators=(",", ":")),),
                )
                self.db.commit()
            except Exception:
                self.db.rollback()
                raise

    def _load_ledger(self) -> dict[str, Any]:
        ledger = self._load_root_state().get("paper_ledger")
        if not isinstance(ledger, dict):
            raise RuntimeError("paper_ledger was not initialized")
        return copy.deepcopy(ledger)

    def _save_ledger(self, ledger: dict[str, Any]) -> None:
        """Persist the ledger under a write lock, merging with the latest root state."""
        with self._lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                root = self._load_root_state()
                root["paper_ledger"] = ledger
                self.db.execute(
                    "UPDATE live_state SET payload=? WHERE id=1",
                    (json.dumps(root, separators=(",", ":")),),
                )
                self.db.commit()
            except Exception:
                self.db.rollback()
                raise

    def _mutate(self, callback: Callable[[dict[str, Any]], Any]) -> Any:
        """Serialize the complete ledger read/modify/write transaction."""
        with self._lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                root = self._load_root_state()
                ledger = root.get("paper_ledger")
                if not isinstance(ledger, dict):
                    ledger = self._default_ledger()
                result = callback(ledger)
                root["paper_ledger"] = ledger
                self.db.execute(
                    "UPDATE live_state SET payload=? WHERE id=1",
                    (json.dumps(root, separators=(",", ":")),),
                )
                self.db.commit()
                return copy.deepcopy(result)
            except Exception:
                self.db.rollback()
                raise

    def _rules(self) -> dict[str, Any]:
        if self.rules is None:
            self.rules = self.exchange_info()
        return self.rules

    def _step_size(self) -> Decimal:
        rules = self._rules()
        return _decimal(rules.get("market_step_size") or rules.get("step_size") or "0.00000001")

    def _min_qty(self) -> Decimal:
        rules = self._rules()
        return _decimal(rules.get("market_min_qty") or rules.get("min_qty") or "0")

    def _min_notional(self) -> Decimal:
        return _decimal(self._rules().get("min_notional", "0"))

    def _raise_not_found(self, message: str) -> None:
        # The existing worker treats Binance's -2013 as a normal "not found" lookup.
        from live_trader import BinanceAPIError
        raise BinanceAPIError(404, {"code": -2013, "msg": message})

    @staticmethod
    def _public_order(order: dict[str, Any]) -> dict[str, Any]:
        result = copy.deepcopy(order)
        result.pop("_trades", None)
        return result

    def _new_order(
        self,
        ledger: dict[str, Any],
        *,
        side: str,
        order_type: str,
        quantity: Decimal,
        quote: Decimal,
        price: Decimal,
        client_order_id: str,
        order_list_id: int = -1,
        status: str = "FILLED",
        commission: Decimal = Decimal("0"),
    ) -> dict[str, Any]:
        order_id = int(ledger["next_order_id"])
        ledger["next_order_id"] = order_id + 1
        trade_id = int(ledger["next_trade_id"])
        ledger["next_trade_id"] = trade_id + 1
        trade = {
            "symbol": "BTCUSD",
            "id": trade_id,
            "orderId": order_id,
            "orderListId": order_list_id,
            "price": format(price, "f"),
            "qty": format(quantity, "f"),
            "quoteQty": format(quote, "f"),
            "commission": format(commission, "f"),
            "commissionAsset": "USD",
            "time": int(time.time() * 1000),
            "isBuyer": side == "BUY",
            "isMaker": False,
            "isBestMatch": True,
        }
        order = {
            "symbol": "BTCUSD",
            "orderId": order_id,
            "orderListId": order_list_id,
            "clientOrderId": client_order_id,
            "transactTime": int(time.time() * 1000),
            "price": format(price, "f"),
            "origQty": format(quantity, "f"),
            "executedQty": format(quantity if status == "FILLED" else Decimal("0"), "f"),
            "cummulativeQuoteQty": format(quote if status == "FILLED" else Decimal("0"), "f"),
            "status": status,
            "timeInForce": "GTC",
            "type": order_type,
            "side": side,
            "fills": [{
                "price": format(price, "f"),
                "qty": format(quantity, "f"),
                "commission": format(commission, "f"),
                "commissionAsset": "USD",
            }] if status == "FILLED" else [],
            "_trades": [trade] if status == "FILLED" else [],
        }
        ledger["orders"][str(order_id)] = order
        return order

    def sync_time(self) -> None:
        method = getattr(self.market, "sync_time", None)
        if callable(method):
            method()

    def exchange_info(self) -> dict[str, Any]:
        return self.market.exchange_info()

    def my_filters(self) -> dict[str, Any]:
        return {"assetFilters": []}

    def klines(self, interval: str, limit: int = 120) -> list[list[Any]]:
        return self.market.klines(interval, limit)

    def ticker_price(self) -> Decimal:
        return _decimal(self.market.ticker_price())

    def fetch_ticker(self, _symbol: str) -> dict[str, Any]:
        return {"last": float(self.ticker_price())}

    def account(self) -> dict[str, Any]:
        ledger = self._load_ledger()
        return {
            "makerCommission": 0,
            "takerCommission": 0,
            "buyerCommission": 0,
            "sellerCommission": 0,
            "canTrade": True,
            "canWithdraw": False,
            "canDeposit": False,
            "balances": [
                {"asset": "USD", "free": ledger["cash_usd"], "locked": "0"},
                {"asset": "BTC", "free": ledger["asset_btc"], "locked": "0"},
            ],
        }

    @staticmethod
    def free_balance(account: dict[str, Any], asset: str) -> Decimal:
        for row in account.get("balances", []):
            if row.get("asset") == asset.upper():
                return _decimal(row.get("free", "0"))
        return Decimal("0")

    def fetch_balance(self) -> dict[str, Any]:
        account = self.account()
        return {
            asset: {
                "free": float(self.free_balance(account, asset)),
                "used": 0.0,
                "total": float(self.free_balance(account, asset)),
            }
            for asset in ("USD", "BTC")
        }

    def open_orders(self) -> list[dict[str, Any]]:
        ledger = self._load_ledger()
        return [
            self._public_order(order)
            for order in ledger["orders"].values()
            if int(order.get("orderListId", -1)) == -1
            and order.get("status") in ("NEW", "PARTIALLY_FILLED")
        ]

    def open_oco_lists(self) -> list[dict[str, Any]]:
        ledger = self._load_ledger()
        return [
            copy.deepcopy(group)
            for group in ledger["oco_groups"].values()
            if group.get("listOrderStatus") == "EXECUTING"
        ]

    def test_market_buy(self, quote_amount: Decimal) -> None:
        quote = _decimal(quote_amount)
        price = self.ticker_price()
        if quote <= 0 or quote < self._min_notional():
            raise PaperAPIError(400, {"code": "MIN_NOTIONAL", "msg": "quote amount below minimum"})
        if quote + quote * self.fee_rate > self.free_balance(self.account(), "USD"):
            raise PaperAPIError(400, {"code": "INSUFFICIENT_BALANCE", "msg": "insufficient PAPER USD"})
        quantity = _floor_step(quote / price, self._step_size())
        actual_quote = quantity * price
        if quantity < self._min_qty() or actual_quote < self._min_notional():
            raise PaperAPIError(400, {"code": "MIN_NOTIONAL", "msg": "rounded PAPER order below minimum"})

    def market_buy(self, quote_amount: Decimal, client_order_id: str) -> dict[str, Any]:
        quote_budget = _decimal(quote_amount)
        price = self.ticker_price()
        step = self._step_size()
        quantity = _floor_step(quote_budget / price, step)
        quote_cost = quantity * price
        min_qty = self._min_qty()
        min_notional = self._min_notional()
        fee = quote_cost * self.fee_rate

        def apply(ledger: dict[str, Any]) -> dict[str, Any]:
            for existing in ledger["orders"].values():
                if existing.get("clientOrderId") == client_order_id:
                    if existing.get("side") != "BUY":
                        raise PaperAPIError(409, {"code": "CLIENT_ORDER_ID_CONFLICT"})
                    return self._public_order(existing)
            cash = _decimal(ledger["cash_usd"])
            if quote_budget <= 0 or quantity < min_qty or quote_cost < min_notional:
                raise PaperAPIError(400, {"code": "MIN_NOTIONAL", "msg": "rounded PAPER buy below exchange minimum"})
            if quote_cost + fee > cash:
                raise PaperAPIError(400, {"code": "INSUFFICIENT_BALANCE", "msg": "insufficient PAPER USD"})
            ledger["cash_usd"] = format(cash - quote_cost - fee, "f")
            ledger["asset_btc"] = format(_decimal(ledger["asset_btc"]) + quantity, "f")
            order = self._new_order(
                ledger, side="BUY", order_type="MARKET", quantity=quantity,
                quote=quote_cost, price=price, client_order_id=client_order_id,
                commission=fee,
            )
            return self._public_order(order)

        return self._mutate(apply)

    def market_sell(self, quantity: Decimal, client_order_id: str) -> dict[str, Any]:
        requested = _decimal(quantity)
        price = self.ticker_price()
        qty = _floor_step(requested, self._step_size())
        quote = qty * price
        fee = quote * self.fee_rate

        def apply(ledger: dict[str, Any]) -> dict[str, Any]:
            for existing in ledger["orders"].values():
                if existing.get("clientOrderId") == client_order_id:
                    if existing.get("side") != "SELL":
                        raise PaperAPIError(409, {"code": "CLIENT_ORDER_ID_CONFLICT"})
                    return self._public_order(existing)
            available = _decimal(ledger["asset_btc"])
            if qty <= 0 or qty < self._min_qty() or quote < self._min_notional():
                raise PaperAPIError(400, {"code": "MIN_NOTIONAL", "msg": "rounded PAPER sell below minimum"})
            if qty > available:
                raise PaperAPIError(400, {"code": "INSUFFICIENT_BALANCE", "msg": "insufficient PAPER BTC"})
            ledger["asset_btc"] = format(available - qty, "f")
            ledger["cash_usd"] = format(_decimal(ledger["cash_usd"]) + quote - fee, "f")
            order = self._new_order(
                ledger, side="SELL", order_type="MARKET", quantity=qty,
                quote=quote, price=price, client_order_id=client_order_id,
                commission=fee,
            )
            return self._public_order(order)

        return self._mutate(apply)

    def get_order(self, client_order_id: str) -> dict[str, Any]:
        ledger = self._load_ledger()
        for order in ledger["orders"].values():
            if order.get("clientOrderId") == client_order_id:
                return self._public_order(order)
        self._raise_not_found("PAPER order not found")
        raise AssertionError("unreachable")

    def get_order_by_id(self, order_id: int) -> dict[str, Any]:
        ledger = self._load_ledger()
        order = ledger["orders"].get(str(int(order_id)))
        if order is None:
            self._raise_not_found("PAPER order not found")
        return self._public_order(order)

    def my_trades(self, order_id: int) -> list[dict[str, Any]]:
        ledger = self._load_ledger()
        order = ledger["orders"].get(str(int(order_id)))
        if order is None:
            self._raise_not_found("PAPER order not found")
        return copy.deepcopy(order.get("_trades", []))

    def create_oco_sell(
        self,
        quantity: Decimal,
        target_price: Decimal,
        stop_price: Decimal,
        list_client_order_id: str,
    ) -> dict[str, Any]:
        qty = _floor_step(_decimal(quantity), self._step_size())
        target = _ceil_step(_decimal(target_price), _decimal(self._rules().get("tick_size", "0.01")))
        stop = _floor_step(_decimal(stop_price), _decimal(self._rules().get("tick_size", "0.01")))
        current = self.ticker_price()

        def apply(ledger: dict[str, Any]) -> dict[str, Any]:
            existing = ledger["oco_groups"].get(list_client_order_id)
            if existing is not None:
                return copy.deepcopy(existing)
            if qty <= 0 or qty < self._min_qty() or qty > _decimal(ledger["asset_btc"]):
                raise PaperAPIError(400, {"code": "INSUFFICIENT_BALANCE", "msg": "invalid PAPER OCO quantity"})
            if not (stop < current < target):
                raise PaperAPIError(400, {"code": "INVALID_OCO", "msg": "expected stop < current price < target"})
            list_id = int(ledger["next_list_id"])
            ledger["next_list_id"] = list_id + 1
            limit_id = int(ledger["next_order_id"])
            stop_id = limit_id + 1
            ledger["next_order_id"] = stop_id + 1
            common = {
                "symbol": "BTCUSD",
                "orderListId": list_id,
                "clientOrderId": "",
                "origQty": format(qty, "f"),
                "executedQty": "0",
                "cummulativeQuoteQty": "0",
                "status": "NEW",
                "side": "SELL",
            }
            limit_order = {
                **common, "orderId": limit_id, "clientOrderId": list_client_order_id + "-tp",
                "price": format(target, "f"), "stopPrice": "0",
                "type": "LIMIT_MAKER", "timeInForce": "GTC", "fills": [], "_trades": [],
            }
            stop_order = {
                **common, "orderId": stop_id, "clientOrderId": list_client_order_id + "-sl",
                "price": "0", "stopPrice": format(stop, "f"),
                "type": "STOP_LOSS", "timeInForce": "GTC", "fills": [], "_trades": [],
            }
            ledger["orders"][str(limit_id)] = limit_order
            ledger["orders"][str(stop_id)] = stop_order
            group = {
                "orderListId": list_id,
                "contingencyType": "OCO",
                "listStatusType": "EXEC_STARTED",
                "listOrderStatus": "EXECUTING",
                "listClientOrderId": list_client_order_id,
                "transactionTime": int(time.time() * 1000),
                "symbol": "BTCUSD",
                "orders": [
                    {"symbol": "BTCUSD", "orderId": limit_id, "clientOrderId": limit_order["clientOrderId"]},
                    {"symbol": "BTCUSD", "orderId": stop_id, "clientOrderId": stop_order["clientOrderId"]},
                ],
                "orderReports": [],
                "quantity": format(qty, "f"),
                "target_price": format(target, "f"),
                "stop_price": format(stop, "f"),
            }
            ledger["oco_groups"][list_client_order_id] = group
            return group

        return self._mutate(apply)

    def _fill_oco_leg(self, ledger: dict[str, Any], group: dict[str, Any], leg_index: int, fill_price: Decimal) -> bool:
        qty = _decimal(group["quantity"])
        available = _decimal(ledger["asset_btc"])
        if available < qty:
            group["listOrderStatus"] = "REJECT"
            group["listStatusType"] = "REJECT"
            for item in group["orders"]:
                order = ledger["orders"][str(item["orderId"])]
                order["status"] = "REJECTED"
            return False

        winner_ref = group["orders"][leg_index]
        loser_ref = group["orders"][1 - leg_index]
        winner = ledger["orders"][str(winner_ref["orderId"])]
        loser = ledger["orders"][str(loser_ref["orderId"])]
        quote = qty * fill_price
        fee = quote * self.fee_rate
        ledger["asset_btc"] = format(available - qty, "f")
        ledger["cash_usd"] = format(_decimal(ledger["cash_usd"]) + quote - fee, "f")
        trade_id = int(ledger["next_trade_id"])
        ledger["next_trade_id"] = trade_id + 1
        trade = {
            "symbol": "BTCUSD", "id": trade_id, "orderId": winner["orderId"],
            "orderListId": group["orderListId"], "price": format(fill_price, "f"),
            "qty": format(qty, "f"), "quoteQty": format(quote, "f"),
            "commission": format(fee, "f"), "commissionAsset": "USD",
            "time": int(time.time() * 1000), "isBuyer": False,
            "isMaker": leg_index == 0, "isBestMatch": True,
        }
        winner.update({
            "price": format(fill_price, "f"), "executedQty": format(qty, "f"),
            "cummulativeQuoteQty": format(quote, "f"), "status": "FILLED",
            "fills": [{
                "price": format(fill_price, "f"), "qty": format(qty, "f"),
                "commission": format(fee, "f"), "commissionAsset": "USD",
            }],
            "_trades": [trade],
        })
        loser["status"] = "CANCELED"
        group["listOrderStatus"] = "ALL_DONE"
        group["listStatusType"] = "EXEC_FINISHED"
        group["orderReports"] = [
            self._public_order(winner), self._public_order(loser)
        ]
        return True

    def get_oco(self, list_client_order_id: str) -> dict[str, Any]:
        # Binance kline result is [closed candle, current/open candle] for limit=2.
        candles = self.klines("1m", limit=2)
        closed = candles[-2] if len(candles) >= 2 else None

        def apply(ledger: dict[str, Any]) -> dict[str, Any]:
            group = ledger["oco_groups"].get(list_client_order_id)
            if group is None:
                self._raise_not_found("PAPER OCO list not found")
            if group.get("listOrderStatus") == "EXECUTING" and closed is not None:
                low = _decimal(closed[3])
                high = _decimal(closed[2])
                stop = _decimal(group["stop_price"])
                target = _decimal(group["target_price"])
                # Conservative ambiguity policy: stop wins if one candle touches both.
                if low <= stop:
                    self._fill_oco_leg(ledger, group, 1, stop)
                elif high >= target:
                    self._fill_oco_leg(ledger, group, 0, target)
            return group

        return self._mutate(apply)

    def cancel_oco(self, list_client_order_id: str) -> dict[str, Any]:
        # Do not call get_oco here: cancellation must never cause a synthetic fill.
        def apply(ledger: dict[str, Any]) -> dict[str, Any]:
            group = ledger["oco_groups"].get(list_client_order_id)
            if group is None:
                self._raise_not_found("PAPER OCO list not found")
            if group.get("listOrderStatus") == "EXECUTING":
                group["listOrderStatus"] = "ALL_DONE"
                group["listStatusType"] = "ALL_DONE"
                for item in group["orders"]:
                    order = ledger["orders"][str(item["orderId"])]
                    if order.get("status") == "NEW":
                        order["status"] = "CANCELED"
            return group
        return self._mutate(apply)
