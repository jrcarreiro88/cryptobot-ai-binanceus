"""Fail-closed live execution for Binance.US BTC/USD spot.

Live orders are opt-in, bounded, exchange-protected with a server-side OCO,
and reconciled from Binance after timeouts/restarts. No withdrawal endpoints.
"""
import json
import logging
import os
import uuid
from datetime import datetime, timezone

log = logging.getLogger("btc-daytrader.live")
SYMBOL = "BTC/USD"
RAW_SYMBOL = "BTCUSD"
ORDER_CAP_USD = 10.0
EXPOSURE_CAP_USD = 20.0
DAILY_LOSS_LIMIT_USD = 5.0
MAX_SLIPPAGE = 0.0015
FEE_FALLBACK = None


class LiveExecutionError(RuntimeError):
    pass


def _f(value, default=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _status(order):
    return str((order or {}).get("status", "")).upper()


class BinanceUSLive:
    """One bot-owned BTC position at a time; never sells untracked BTC."""

    def __init__(self, exchange, connection):
        self.exchange = exchange
        self.con = connection
        self.con.execute(
            "CREATE TABLE IF NOT EXISTS live_state "
            "(id INTEGER PRIMARY KEY CHECK(id=1), payload TEXT NOT NULL)"
        )
        self.con.execute(
            "CREATE TABLE IF NOT EXISTS live_events "
            "(id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, "
            "kind TEXT NOT NULL, payload TEXT NOT NULL)"
        )
        self.con.execute(
            "INSERT OR IGNORE INTO live_state(id,payload) VALUES(1,?)",
            (json.dumps({
                "position": None, "intent": None, "fundingIntent": None, "halted": False,
                "last_bar": 0, "daily_pnl": 0.0, "day": ""
            }),)
        )
        self.con.commit()

    def _state(self):
        row = self.con.execute(
            "SELECT payload FROM live_state WHERE id=1"
        ).fetchone()
        return json.loads(row[0])

    def _save(self, state):
        self.con.execute(
            "UPDATE live_state SET payload=? WHERE id=1",
            (json.dumps(state, separators=(",", ":")),)
        )
        self.con.commit()

    def _event(self, kind, payload):
        self.con.execute(
            "INSERT INTO live_events(ts,kind,payload) VALUES(?,?,?)",
            (datetime.now(timezone.utc).isoformat(), kind,
             json.dumps(payload, separators=(",", ":"), default=str))
        )
        self.con.commit()

    def _private(self, method, params=None):
        fn = getattr(self.exchange, method, None)
        if not callable(fn):
            raise LiveExecutionError("CCXT não oferece o endpoint privado " + method)
        return fn(params or {})

    def _account(self):
        account = self._private("privateGetAccount")
        if account.get("canTrade") is not True:
            raise LiveExecutionError("A chave Binance.US não confirmou permissão de trade.")
        return account

    def _balances(self):
        balance = self.exchange.fetch_balance()
        usd = _f((balance.get("USD") or {}).get("free"))
        btc = _f((balance.get("BTC") or {}).get("free"))
        return usd, btc

    def _fee_rate(self):
        fee = self.exchange.fetch_trading_fee(SYMBOL)
        rate = _f((fee or {}).get("taker"), -1)
        if rate < 0 or rate >= 0.02:
            raise LiveExecutionError("Taxa taker não pôde ser confirmada; compra bloqueada.")
        return rate

    def _fund_quote_from_btc(self, quote_usd, fee_rate):
        """Convert only the shortfall needed for one capped entry, per prior user approval."""
        usd, btc = self._balances()
        market = self.exchange.market(SYMBOL)
        min_cost = _f(((market.get("limits") or {}).get("cost") or {}).get("min"), 1.0)
        if usd + 1e-8 >= min_cost:
            return
        shortfall = quote_usd - usd
        target_quote = min(ORDER_CAP_USD,
                           max(min_cost, shortfall * (1 + fee_rate + 0.002)))
        book = self.exchange.fetch_order_book(SYMBOL, limit=50)
        bids = book.get("bids") or []
        if not bids:
            raise LiveExecutionError("Sem bids para converter somente o BTC necessário.")
        best_bid = _f(bids[0][0])
        remaining = target_quote
        estimated_qty = 0.0
        for price, amount in bids:
            price, amount = _f(price), _f(amount)
            if price <= 0 or amount <= 0:
                continue
            if price < best_bid * (1 - MAX_SLIPPAGE):
                break
            take = min(amount, remaining / price)
            estimated_qty += take
            remaining -= take * price
            if remaining <= 1e-8:
                break
        if remaining > 0.01 or estimated_qty <= 0:
            raise LiveExecutionError("Liquidez insuficiente para converter BTC dentro do slippage.")
        if btc + 1e-12 < estimated_qty * 1.002:
            raise LiveExecutionError("BTC livre insuficiente para converter apenas o valor necessário.")
        client_id = "BTCDTFUND" + uuid.uuid4().hex[:18]
        self._private("privatePostOrderTest", {
            "symbol": RAW_SYMBOL, "side": "SELL", "type": "MARKET",
            "quoteOrderQty": self.exchange.cost_to_precision(SYMBOL, target_quote),
            "newOrderRespType": "FULL"
        })
        state = self._state()
        if state.get("fundingIntent"):
            raise LiveExecutionError("Conversão anterior pendente; novas conversões bloqueadas.")
        state["fundingIntent"] = {
            "clientOrderId": client_id, "quote": target_quote,
            "createdAt": datetime.now(timezone.utc).isoformat()
        }
        self._save(state)
        self._event("BTC_TO_USD_INTENT", {"clientOrderId": client_id, "quote": target_quote})
        try:
            order = self._private("privatePostOrder", {
                "symbol": RAW_SYMBOL, "side": "SELL", "type": "MARKET",
                "quoteOrderQty": self.exchange.cost_to_precision(SYMBOL, target_quote),
                "newClientOrderId": client_id, "newOrderRespType": "FULL"
            })
        except Exception:
            try:
                order = self._query_order_by_client_id(client_id)
            except Exception as exc:
                state = self._state()
                state["halted"] = True
                self._save(state)
                raise LiveExecutionError("Resultado da conversão desconhecido; robô travado.") from exc
        if _status(order) in ("NEW", "PARTIALLY_FILLED"):
            self._private("privateDeleteOrder", {
                "symbol": RAW_SYMBOL, "origClientOrderId": client_id
            })
            order = self._query_order_by_client_id(client_id)
        if _status(order) not in ("FILLED", "PARTIALLY_FILLED", "EXPIRED", "CANCELED"):
            state = self._state()
            state["halted"] = True
            self._save(state)
            raise LiveExecutionError("Conversão BTC/USD sem estado final confirmado.")
        proceeds = _f(order.get("cummulativeQuoteQty"))
        if proceeds <= 0:
            state = self._state()
            state["halted"] = True
            self._save(state)
            raise LiveExecutionError("Conversão não gerou saldo USD confirmado.")
        state = self._state()
        state["fundingIntent"] = None
        self._save(state)
        self._event("BTC_TO_USD_FILLED", {
            "orderId": order.get("orderId"), "quoteProceeds": proceeds,
            "executedQty": order.get("executedQty"), "status": _status(order)
        })
        usd_after, _ = self._balances()
        if usd_after + 1e-8 < min_cost:
            raise LiveExecutionError("Conversão executada, mas saldo USD não cobre o notional mínimo.")

    def preflight(self, quote_usd):
        """Validate account, funding, market depth, and test endpoints."""
        self._account()
        fee_rate = self._fee_rate()
        if quote_usd > ORDER_CAP_USD or quote_usd > EXPOSURE_CAP_USD:
            raise LiveExecutionError("Limite interno de ordem/exposição excedido.")
        market = self.exchange.market(SYMBOL)
        min_cost = _f(((market.get("limits") or {}).get("cost") or {}).get("min"), 0)
        if min_cost and quote_usd + 1e-8 < min_cost:
            raise LiveExecutionError("Ordem abaixo do notional mínimo do mercado.")
        usd, _ = self._balances()
        if usd + 1e-8 < min_cost:
            self._fund_quote_from_btc(quote_usd, fee_rate)
            usd, _ = self._balances()
        effective_quote = min(quote_usd, max(0.0, usd - 0.01))
        if effective_quote + 1e-8 < min_cost:
            raise LiveExecutionError("Saldo USD livre insuficiente após conversão limitada.")
        book = self.exchange.fetch_order_book(SYMBOL, limit=50)
        asks = book.get("asks") or []
        if not asks:
            raise LiveExecutionError("Livro de ofertas sem asks; compra bloqueada.")
        best_ask = _f(asks[0][0])
        remaining = effective_quote
        estimated_qty = 0.0
        estimated_cost = 0.0
        for price, amount in asks:
            price, amount = _f(price), _f(amount)
            if price <= 0 or amount <= 0:
                continue
            if price > best_ask * (1 + MAX_SLIPPAGE):
                break
            take = min(amount, remaining / price)
            estimated_qty += take
            estimated_cost += take * price
            remaining -= take * price
            if remaining <= 1e-8:
                break
        if remaining > 0.01:
            raise LiveExecutionError("Liquidez insuficiente dentro do limite de slippage de 0,15%.")
        avg = estimated_cost / estimated_qty if estimated_qty else 0
        if avg > best_ask * (1 + MAX_SLIPPAGE):
            raise LiveExecutionError("Slippage estimado excede 0,15%.")
        qty = self.exchange.amount_to_precision(SYMBOL, estimated_qty)
        stop = self.exchange.price_to_precision(SYMBOL, best_ask * 0.98)
        # Binance.US test endpoint validates signed order syntax/permissions, not fills.
        self._private("privatePostOrderTest", {
            "symbol": RAW_SYMBOL, "side": "BUY", "type": "MARKET",
            "quoteOrderQty": self.exchange.cost_to_precision(SYMBOL, effective_quote),
            "newOrderRespType": "FULL"
        })
        self._private("privatePostOrderTest", {
            "symbol": RAW_SYMBOL, "side": "SELL", "type": "STOP_LOSS",
            "quantity": qty, "stopPrice": stop
        })
        return {"fee_rate": fee_rate, "estimated_qty": estimated_qty,
                "estimated_avg": avg, "usd_free": usd, "btc_free": self._balances()[1],
                "quote_usd": effective_quote}

    def _query_order_by_client_id(self, client_id):
        return self._private("privateGetOrder", {
            "symbol": RAW_SYMBOL, "origClientOrderId": client_id
        })

    def _query_oco(self, order_list_id):
        return self._private("privateGetOrderList", {"orderListId": order_list_id})

    def _query_oco_by_client_id(self, client_id):
        return self._private("privateGetOrderList", {"origClientOrderId": client_id})

    def _oco_has_two_live_legs(self, oco):
        legs = oco.get("orderReports") or oco.get("orders") or []
        if len(legs) != 2:
            return False
        for leg in legs:
            detail = leg
            if not _status(leg):
                detail = self._private("privateGetOrder", {
                    "symbol": RAW_SYMBOL, "orderId": leg.get("orderId")
                })
            if _status(detail) != "NEW":
                return False
        return True

    def _trades_for_order(self, order_id):
        return self._private("privateGetMyTrades", {
            "symbol": RAW_SYMBOL, "orderId": order_id, "limit": 1000
        })

    def _buy_fills(self, order):
        order_id = order.get("orderId")
        fills = order.get("fills") or []
        if not fills and order_id is not None:
            fills = self._trades_for_order(order_id)
        executed = _f(order.get("executedQty"))
        quote = _f(order.get("cummulativeQuoteQty"))
        base_fee = 0.0
        quote_fee = 0.0
        fee_other = 0.0
        for fill in fills:
            commission = _f(fill.get("commission"))
            asset = str(fill.get("commissionAsset", "")).upper()
            if asset == "BTC":
                base_fee += commission
            elif asset == "USD":
                quote_fee += commission
            elif commission:
                fee_other += commission
        net_qty = max(0.0, executed - base_fee)
        if quote <= 0 and fills:
            quote = sum(_f(x.get("quoteQty"), _f(x.get("qty")) * _f(x.get("price"))) for x in fills)
        return net_qty, quote + quote_fee, base_fee, fee_other

    def _protect(self, position, client_prefix):
        qty = self.exchange.amount_to_precision(SYMBOL, position["qty"])
        if _f(qty) <= 0:
            raise LiveExecutionError("Quantidade preenchida ficou abaixo da precisão negociável.")
        last = _f(self.exchange.fetch_ticker(SYMBOL).get("last"))
        stop = _f(position["stop"])
        target = _f(position["target"])
        if not (0 < stop < last < target):
            raise LiveExecutionError("Preço atual não satisfaz as condições de preço da OCO.")
        list_client_id = client_prefix[:30]
        result = self._private("privatePostOrderOco", {
            "symbol": RAW_SYMBOL, "side": "SELL", "quantity": qty,
            "price": self.exchange.price_to_precision(SYMBOL, target),
            "stopPrice": self.exchange.price_to_precision(SYMBOL, stop),
            # Omitting stopLimitPrice requests Binance.US STOP_LOSS (market) leg.
            "listClientOrderId": list_client_id,
            "newOrderRespType": "FULL"
        })
        list_id = result.get("orderListId")
        if list_id is None:
            # A lost/ambiguous response must be reconciled, never blindly retried.
            result = self._query_oco_by_client_id(list_client_id)
            list_id = result.get("orderListId")
        if list_id is None:
            raise LiveExecutionError("A Binance.US não confirmou o identificador da OCO.")
        verified = self._query_oco(list_id)
        list_status = str(verified.get("listOrderStatus", "")).upper()
        if list_status not in ("EXECUTING", "EXEC_STARTED") or not self._oco_has_two_live_legs(verified):
            raise LiveExecutionError("OCO criada, mas suas duas pernas não foram confirmadas ativas.")
        position["orderListId"] = int(list_id)
        position["listClientOrderId"] = list_client_id
        position["protection"] = "CONFIRMED"
        position["protectedQty"] = _f(qty)
        return verified

    def enter(self, atr_value, bar):
        state = self._state()
        if state.get("halted") or state.get("position") or state.get("intent"):
            return "BLOCKED"
        now_day = datetime.now(timezone.utc).date().isoformat()
        if state.get("day") != now_day:
            state["day"], state["daily_pnl"] = now_day, 0.0
        if _f(state.get("daily_pnl")) <= -DAILY_LOSS_LIMIT_USD:
            state["halted"] = True
            self._save(state)
            return "DAILY_STOP"
        quote = min(ORDER_CAP_USD, EXPOSURE_CAP_USD)
        preflight = self.preflight(quote)
        quote = preflight["quote_usd"]
        atr_value = _f(atr_value)
        if atr_value <= 0:
            raise LiveExecutionError("ATR inválido; compra bloqueada.")
        estimated_stop = preflight["estimated_avg"] - 1.5 * atr_value
        estimated_last = _f(self.exchange.fetch_ticker(SYMBOL).get("last"))
        friction = preflight["fee_rate"] + MAX_SLIPPAGE
        estimated_risk = (preflight["estimated_avg"] - estimated_stop) * preflight["estimated_qty"] + quote * 2 * friction
        if not (0 < estimated_stop < estimated_last) or estimated_risk > DAILY_LOSS_LIMIT_USD:
            raise LiveExecutionError("Stop/risk pré-calculado não cabe no limite diário de perda; compra bloqueada.")
        client_id = "BTCDTBUY" + uuid.uuid4().hex[:20]
        state["intent"] = {"clientOrderId": client_id, "bar": int(bar),
                           "quote": quote, "atr": float(atr_value),
                           "fee_rate": preflight["fee_rate"],
                           "createdAt": datetime.now(timezone.utc).isoformat()}
        state["last_bar"] = int(bar)
        self._save(state)
        self._event("BUY_INTENT", {"clientOrderId": client_id, "quote": quote})
        try:
            order = self._private("privatePostOrder", {
                "symbol": RAW_SYMBOL, "side": "BUY", "type": "MARKET",
                "quoteOrderQty": self.exchange.cost_to_precision(SYMBOL, quote),
                "newClientOrderId": client_id, "newOrderRespType": "FULL"
            })
        except Exception:
            # Network timeout can occur after the exchange accepted the order.
            try:
                order = self._query_order_by_client_id(client_id)
            except Exception as exc:
                state = self._state()
                state["halted"] = True
                self._save(state)
                self._event("BUY_UNKNOWN", {"clientOrderId": client_id, "error": str(exc)})
                raise LiveExecutionError("Estado da compra desconhecido; robô travado para evitar duplicidade.") from exc
        status = _status(order)
        if status in ("NEW", "PARTIALLY_FILLED"):
            try:
                self._private("privateDeleteOrder", {
                    "symbol": RAW_SYMBOL, "origClientOrderId": client_id
                })
                order = self._query_order_by_client_id(client_id)
                status = _status(order)
            except Exception as exc:
                state = self._state()
                state["halted"] = True
                self._save(state)
                raise LiveExecutionError("Não foi possível encerrar a parte não preenchida da compra.") from exc
        if status not in ("FILLED", "EXPIRED", "CANCELED", "REJECTED"):
            state = self._state()
            state["halted"] = True
            self._save(state)
            raise LiveExecutionError("Compra sem estado terminal/confirmado; novas ordens bloqueadas.")
        return self._adopt_entry(order, state["intent"])


    def _adopt_entry(self, order, intent):
        status = _status(order)
        net_qty, quote_cost, base_fee, fee_other = self._buy_fills(order)
        if net_qty <= 0:
            state = self._state()
            state["intent"] = None
            self._save(state)
            self._event("BUY_NO_FILL", {"status": status, "orderId": order.get("orderId")})
            return "NO_FILL"
        avg = quote_cost / max(_f(order.get("executedQty")), 1e-12)
        if avg <= 0:
            state = self._state()
            state["halted"] = True
            self._save(state)
            raise LiveExecutionError("Preço médio de preenchimento não pôde ser calculado.")
        fee_rate = _f(intent.get("fee_rate"), -1)
        if fee_rate < 0:
            state = self._state()
            state["halted"] = True
            self._save(state)
            raise LiveExecutionError("Taxa original da ordem não foi persistida.")
        friction = fee_rate + MAX_SLIPPAGE
        gross_target = (1.02 * (1 + friction) / (1 - friction)) - 1
        target = avg * (1 + gross_target)
        stop = avg - 1.5 * _f(intent.get("atr"))
        if stop <= 0 or stop >= avg:
            state = self._state()
            state["halted"] = True
            self._save(state)
            raise LiveExecutionError("Stop calculado inválido; posição não será ampliada.")
        position = {
            "entryOrderId": order.get("orderId"), "entryClientOrderId": intent["clientOrderId"],
            "entry": avg, "qty": net_qty, "quoteCost": quote_cost,
            "baseFee": base_fee, "otherFee": fee_other,
            "stop": stop, "target": target, "entryStatus": status,
            "enteredAt": datetime.now(timezone.utc).isoformat()
        }
        state = self._state()
        state["position"] = position
        state["intent"] = None
        self._save(state)
        self._event("BUY_FILLED", position)
        try:
            self._protect(position, "BTCDTOCO" + uuid.uuid4().hex[:18])
            state = self._state()
            state["position"] = position
            self._save(state)
            self._event("OCO_CONFIRMED", {
                "orderListId": position["orderListId"],
                "stop": stop, "target": target, "qty": position["protectedQty"]
            })
        except Exception as exc:
            state = self._state()
            state["halted"] = True
            state["position"] = position
            state["position"]["protection"] = "UNKNOWN"
            self._save(state)
            self._event("PROTECTION_FAILED", {"error": str(exc), "position": position})
            raise LiveExecutionError(
                "Compra preenchida, mas a proteção OCO não foi confirmada. Robô travado; "
                "não fará nova compra nem venda automática de emergência."
            ) from exc
        return "LIVE_BUY_PROTECTED"

    def reconcile(self):
        state = self._state()
        today = datetime.now(timezone.utc).date().isoformat()
        if state.get("day") != today:
            state["day"] = today
            state["daily_pnl"] = 0.0
            self._save(state)
        if state.get("fundingIntent"):
            funding = state["fundingIntent"]
            try:
                order = self._query_order_by_client_id(funding["clientOrderId"])
            except Exception as exc:
                state["halted"] = True
                self._save(state)
                raise LiveExecutionError("Conversão BTC/USD pendente não pôde ser reconciliada.") from exc
            if _status(order) in ("NEW", "PARTIALLY_FILLED"):
                try:
                    self._private("privateDeleteOrder", {
                        "symbol": RAW_SYMBOL, "origClientOrderId": funding["clientOrderId"]
                    })
                    order = self._query_order_by_client_id(funding["clientOrderId"])
                except Exception as exc:
                    state["halted"] = True
                    self._save(state)
                    raise LiveExecutionError("Não foi possível cancelar/reconciliar conversão parcial.") from exc
            if _status(order) not in ("FILLED", "EXPIRED", "CANCELED", "REJECTED"):
                state["halted"] = True
                self._save(state)
                raise LiveExecutionError("Conversão ainda não está em estado terminal.")
            if _f(order.get("cummulativeQuoteQty")) <= 0:
                state["halted"] = True
                self._save(state)
                raise LiveExecutionError("Conversão recuperada sem proceeds confirmados.")
            state["fundingIntent"] = None
            state["halted"] = True
            self._save(state)
            self._event("BTC_TO_USD_RECOVERED", {
                "orderId": order.get("orderId"),
                "quoteProceeds": order.get("cummulativeQuoteQty")
            })
            raise LiveExecutionError("Conversão reconciliada após reinício; robô pausado para nova leitura.")
        if state.get("intent"):
            intent = state["intent"]
            try:
                order = self._query_order_by_client_id(intent["clientOrderId"])
            except Exception as exc:
                state["halted"] = True
                self._save(state)
                raise LiveExecutionError("Não foi possível reconciliar a intenção de compra.") from exc
            if _status(order) in ("NEW", "PARTIALLY_FILLED"):
                try:
                    self._private("privateDeleteOrder", {
                        "symbol": RAW_SYMBOL, "origClientOrderId": intent["clientOrderId"]
                    })
                    order = self._query_order_by_client_id(intent["clientOrderId"])
                except Exception as exc:
                    state = self._state()
                    state["halted"] = True
                    self._save(state)
                    raise LiveExecutionError("Não foi possível cancelar/reconciliar compra parcial após reinício.") from exc
            if _status(order) in ("FILLED", "EXPIRED", "CANCELED", "REJECTED"):
                return self._adopt_entry(order, intent)
            state = self._state()
            state["halted"] = True
            self._save(state)
            raise LiveExecutionError("Intenção de compra em estado desconhecido; novas ordens bloqueadas.")
        position = state.get("position")
        if not position:
            # Only inspect bot-tagged open orders; manual BTC/orders are never touched.
            open_lists = self._private("privateGetOpenOrderList")
            tagged = [x for x in open_lists if str(x.get("listClientOrderId", "")).startswith("BTCDTOCO")]
            if tagged:
                state["halted"] = True
                self._save(state)
                raise LiveExecutionError("Há OCO do robô sem posição local; novas compras bloqueadas.")
            return "FLAT"
        list_id = position.get("orderListId")
        if not list_id:
            state["halted"] = True
            self._save(state)
            raise LiveExecutionError("Posição sem ID OCO; robô travado.")
        try:
            oco = self._query_oco(list_id)
        except Exception as exc:
            state["halted"] = True
            self._save(state)
            raise LiveExecutionError("Falha ao consultar OCO; posição não será alterada.") from exc
        status = str(oco.get("listOrderStatus", "")).upper()
        if status in ("EXECUTING", "EXEC_STARTED"):
            if not self._oco_has_two_live_legs(oco):
                state["halted"] = True
                position["protection"] = "UNKNOWN"
                state["position"] = position
                self._save(state)
                raise LiveExecutionError("Estado de uma perna OCO mudou; proteção não será presumida.")
            return "PROTECTED"
        if status == "ALL_DONE":
            legs = oco.get("orderReports") or oco.get("orders") or []
            filled = []
            for leg in legs:
                detail = leg
                if _status(leg) not in ("FILLED", "PARTIALLY_FILLED"):
                    detail = self._private("privateGetOrder", {
                        "symbol": RAW_SYMBOL, "orderId": leg.get("orderId")
                    })
                if _status(detail) in ("FILLED", "PARTIALLY_FILLED"):
                    filled.append(detail)
            if not filled:
                state["halted"] = True
                self._save(state)
                raise LiveExecutionError("OCO finalizada sem execução identificável.")
            exit_quote = 0.0
            base_out = 0.0
            for report in filled:
                trades = self._trades_for_order(report.get("orderId"))
                if not trades and _f(report.get("executedQty")) > 0:
                    state["halted"] = True
                    self._save(state)
                    raise LiveExecutionError("Fill da OCO sem histórico de trades; saldo não reconciliado.")
                for trade in trades:
                    qty = _f(trade.get("qty"))
                    q = _f(trade.get("quoteQty"), qty * _f(trade.get("price")))
                    fee = _f(trade.get("commission"))
                    asset = str(trade.get("commissionAsset", "")).upper()
                    if asset == "USD":
                        q -= fee
                    elif asset == "BTC":
                        base_out += fee
                    elif fee:
                        state["halted"] = True
                        self._save(state)
                        raise LiveExecutionError("Taxa em ativo terceiro; PnL exige reconciliação.")
                    exit_quote += q
                    base_out += qty
            original_qty = _f(position.get("qty"))
            if base_out <= 0 or base_out > original_qty + 1e-8:
                state["halted"] = True
                self._save(state)
                raise LiveExecutionError("Quantidade de saída excede ou não corresponde à posição do robô.")
            cost_basis_out = _f(position.get("quoteCost")) * min(1.0, base_out / original_qty)
            pnl = exit_quote - cost_basis_out
            remaining_qty = max(0.0, original_qty - base_out)
            state["daily_pnl"] = _f(state.get("daily_pnl")) + pnl
            if remaining_qty > 1e-8:
                protected_qty = _f(self.exchange.amount_to_precision(SYMBOL, remaining_qty))
                if protected_qty <= 0 or abs(protected_qty - remaining_qty) > 1e-8:
                    state["halted"] = True
                    position["qty"] = remaining_qty
                    position["quoteCost"] = max(0.0, _f(position.get("quoteCost")) - cost_basis_out)
                    position["protection"] = "DUST_UNPROTECTED"
                    state["position"] = position
                    self._save(state)
                    raise LiveExecutionError("Restou BTC abaixo da precisão protegível; robô travado.")
                position["qty"] = protected_qty
                position["quoteCost"] = max(0.0, _f(position.get("quoteCost")) - cost_basis_out)
                position["orderListId"] = None
                position["protection"] = "PENDING"
                state["position"] = position
                if state["daily_pnl"] <= -DAILY_LOSS_LIMIT_USD:
                    state["halted"] = True
                self._save(state)
                try:
                    self._protect(position, "BTCDTOCO" + uuid.uuid4().hex[:18])
                    state = self._state()
                    state["position"] = position
                    self._save(state)
                except Exception as exc:
                    state = self._state()
                    state["halted"] = True
                    state["position"] = position
                    state["position"]["protection"] = "UNKNOWN"
                    self._save(state)
                    self._event("PARTIAL_EXIT_REPROTECT_FAILED", {"error": str(exc), "position": position})
                    raise LiveExecutionError("Saída parcial deixou BTC residual sem nova OCO confirmada.") from exc
                self._event("LIVE_PARTIAL_EXIT_REPROTECTED", {
                    "previousOrderListId": list_id, "remainingQty": protected_qty,
                    "exitQuoteNet": exit_quote, "realizedNetPnl": pnl,
                    "newOrderListId": position["orderListId"]
                })
                return "PARTIAL_EXIT_REPROTECTED"
            state["position"] = None
            state["intent"] = None
            if state["daily_pnl"] <= -DAILY_LOSS_LIMIT_USD:
                state["halted"] = True
            self._save(state)
            self._event("LIVE_EXIT_RECONCILED", {
                "orderListId": list_id, "exitQuoteNet": exit_quote,
                "entryQuoteCostAllocated": cost_basis_out, "netPnl": pnl
            })
            return "EXITED"
        state["halted"] = True
        self._save(state)
        raise LiveExecutionError("OCO cancelada/expirada ou estado desconhecido; robô travado.")

    def process(self, signal_data, bar):
        result = self.reconcile()
        if result == "EXITED":
            return "LIVE_EXIT"
        state = self._state()
        if state.get("halted"):
            return "HALTED"
        if state.get("position"):
            return "PROTECTED"
        if signal_data.get("signal") != "BUY" or int(bar) <= int(state.get("last_bar", 0)):
            return "HOLD"
        if _f(state.get("daily_pnl")) <= -DAILY_LOSS_LIMIT_USD:
            state["halted"] = True
            self._save(state)
            return "DAILY_STOP"
        return self.enter(_f(signal_data.get("atr14")), int(bar))
