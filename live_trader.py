"""Live BTC/USD spot day trader for Binance.US.
Live execution is gated by LIVE_TRADING_ENABLED=true and Binance.US HMAC API credentials.
No withdrawals, margin, leverage, or short selling are implemented. Protective exits are OCO orders.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import signal
import sqlite3
import time
import uuid
from datetime import datetime, timezone
from decimal import Decimal, ROUND_DOWN, ROUND_UP
from pathlib import Path
from threading import Event
from typing import Any
from urllib.parse import urlencode

import requests
from ai_trade_gate import OpenAICompatibleTradeGate
from dashboard import start_dashboard
from pine_scalping_strategy import analyze as analyze_pine_scalping

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO").upper(),
                    format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("binanceus-live-daytrader")

API_BASE = os.getenv("BINANCEUS_API_BASE", "https://api.binance.us").rstrip("/")
SYMBOL = os.getenv("BINANCEUS_SYMBOL", "BTCUSD").upper()
DB_PATH = Path(os.getenv("DB_PATH", "/data/live_daytrader.sqlite3"))
POLL_SECONDS = max(3, int(os.getenv("POLL_SECONDS", "5")))
MAX_ORDER_USD = Decimal(os.getenv("MAX_ORDER_USD", "19"))
MAX_EXPOSURE_USD = Decimal(os.getenv("MAX_EXPOSURE_USD", "20"))
MAX_DAILY_LOSS_USD = Decimal(os.getenv("MAX_DAILY_LOSS_USD", "5"))
MAX_RISK_PER_TRADE_USD = Decimal(os.getenv("MAX_RISK_PER_TRADE_USD", "0.50"))
# Live execution remains disabled until historical walk-forward validation passes.
LIVE_STRATEGY_ENABLED = os.getenv("LIVE_STRATEGY_ENABLED", "false").lower() in ("true", "1", "yes", "on")
PAPER_STRATEGY_ENABLED = os.getenv("PAPER_STRATEGY_ENABLED", "true").lower() in ("true", "1", "yes", "on")
RECV_WINDOW = 5000


def strategy_enabled_for_mode() -> bool:
    """Read the execution-mode-specific strategy switch at call time."""
    mode = os.getenv("BOT_MODE", "paper").strip().lower()
    if mode == "paper":
        return os.getenv("PAPER_STRATEGY_ENABLED", "true").strip().lower() in ("true", "1", "yes", "on")
    return os.getenv("LIVE_STRATEGY_ENABLED", "false").strip().lower() in ("true", "1", "yes", "on")

stop_event = Event()


def request_shutdown(*_args: Any) -> None:
    stop_event.set()


for _sig in (signal.SIGINT, signal.SIGTERM):
    signal.signal(_sig, request_shutdown)


class BinanceAPIError(RuntimeError):
    def __init__(self, status_code: int, payload: Any):
        super().__init__(f"Binance.US API HTTP {status_code}: {payload}")
        self.status_code = status_code
        self.payload = payload


class BinanceUS:
    """Signed Binance.US REST client using HMAC-SHA256."""

    def __init__(self, api_key: str, api_secret: str):
        self.api_key = api_key.strip()
        self.api_secret = api_secret.strip()
        self.session = requests.Session()
        self.session.headers.update({"X-MBX-APIKEY": self.api_key, "User-Agent": "CryptoBotAI/1.0"})
        self.time_offset_ms = 0
        self.rules: dict[str, Any] | None = None

    def _request(self, method: str, path: str, params: dict[str, Any] | None = None,
                 signed: bool = False) -> Any:
        verb = method.upper()
        if verb in ("POST", "PUT", "DELETE"):
            mode = os.getenv("BOT_MODE", "paper").strip().lower()
            live_enabled = os.getenv("LIVE_TRADING_ENABLED", "false").strip().lower() in ("true", "1", "yes", "on")
            dry_run = os.getenv("DRY_RUN", "true").strip().lower() in ("true", "1", "yes", "on")
            if mode != "live" or not live_enabled or dry_run:
                raise RuntimeError(
                    "SECURITY_BLOCK: Binance.US mutating request blocked; "
                    "requires BOT_MODE=live, LIVE_TRADING_ENABLED=true and DRY_RUN=false."
                )
        payload = {k: v for k, v in (params or {}).items() if v is not None}
        if signed:
            payload["timestamp"] = int(time.time() * 1000) + self.time_offset_ms
            payload["recvWindow"] = RECV_WINDOW
            encoded_payload = urlencode(payload)
            signature = hmac.new(
                self.api_secret.encode(), encoded_payload.encode(), hashlib.sha256
            ).hexdigest()
            # Send exactly the percent-encoded bytes that were signed.
            request_payload: Any = encoded_payload + "&signature=" + signature
        else:
            request_payload = payload
        url = API_BASE + path
        try:
            if method.upper() in ("GET", "DELETE"):
                response = self.session.request(method.upper(), url, params=request_payload, timeout=(5, 20))
            else:
                headers = {"Content-Type": "application/x-www-form-urlencoded"} if signed else None
                response = self.session.request(
                    method.upper(), url, data=request_payload, headers=headers, timeout=(5, 20)
                )
        except requests.RequestException:
            # Never blindly retry a trade POST: its acceptance may be ambiguous.
            raise
        try:
            data = response.json()
        except ValueError:
            data = {"text": response.text[:1000]}
        if not response.ok:
            raise BinanceAPIError(response.status_code, data)
        if isinstance(data, dict) and isinstance(data.get("code"), int) and data["code"] < 0:
            raise BinanceAPIError(response.status_code, data)
        return data

    def sync_time(self) -> None:
        server = self._request("GET", "/api/v3/time")
        self.time_offset_ms = int(server["serverTime"]) - int(time.time() * 1000)

    def exchange_info(self) -> dict[str, Any]:
        data = self._request("GET", "/api/v3/exchangeInfo", {"symbol": SYMBOL})
        symbols = data.get("symbols", [])
        if not symbols:
            raise RuntimeError(f"Par de negociação {SYMBOL} não encontrado na Binance.US.")
        item = symbols[0]
        if item.get("status") != "TRADING":
            raise RuntimeError(f"{SYMBOL} não está disponível para negociação: {item.get('status')}.")
        if item.get("baseAsset") != "BTC" or item.get("quoteAsset") != "USD":
            raise RuntimeError(f"Par inesperado para este robô: {item.get('symbol')}. Esperado BTC/USD.")
        if item.get("isSpotTradingAllowed") is False:
            raise RuntimeError(f"{SYMBOL} não permite Spot Trading.")
        if item.get("quoteOrderQtyMarketAllowed") is False:
            raise RuntimeError(f"{SYMBOL} não permite compra MARKET por valor em USD (quoteOrderQty).")
        if item.get("quoteOrderQtyMarketAllowed") is not True:
            raise RuntimeError(f"{SYMBOL} não confirmou suporte a quoteOrderQty em ordens MARKET.")
        permission_sets = item.get("permissionSets") or []
        filters = {f["filterType"]: f for f in item.get("filters", []) if f.get("filterType")}
        price_filter = filters.get("PRICE_FILTER", {})
        lot_filter = filters.get("LOT_SIZE", {})
        market_lot = filters.get("MARKET_LOT_SIZE", lot_filter)
        if not price_filter.get("tickSize") or not lot_filter.get("stepSize"):
            raise RuntimeError("Filtros PRICE_FILTER/LOT_SIZE não foram retornados pela Binance.US.")
        market_step = Decimal(str(market_lot.get("stepSize", "0") or "0"))
        if market_step <= 0:
            market_step = Decimal(str(lot_filter["stepSize"]))
        market_min_qty = Decimal(str(market_lot.get("minQty", "0") or "0"))
        if market_min_qty <= 0:
            market_min_qty = Decimal(str(lot_filter.get("minQty", "0") or "0"))
        market_max_qty = Decimal(str(market_lot.get("maxQty", "0") or "0"))
        market_min_notional = Decimal("0")
        market_max_notional = None
        mn = filters.get("MIN_NOTIONAL")
        if mn and mn.get("applyToMarket") is True and mn.get("minNotional") is not None:
            market_min_notional = Decimal(str(mn["minNotional"]))
        nt = filters.get("NOTIONAL")
        if nt:
            if nt.get("applyMinToMarket") is True and nt.get("minNotional") is not None:
                market_min_notional = max(market_min_notional, Decimal(str(nt["minNotional"])))
            if nt.get("applyMaxToMarket") is True and nt.get("maxNotional") is not None:
                market_max_notional = Decimal(str(nt["maxNotional"]))
        return {
            "symbol": item["symbol"],
            "tick_size": Decimal(str(price_filter["tickSize"])),
            "step_size": Decimal(str(lot_filter["stepSize"])),
            "min_qty": Decimal(str(lot_filter.get("minQty", "0"))),
            "market_step_size": market_step,
            "market_min_qty": market_min_qty,
            "market_max_qty": market_max_qty,
            "min_notional": market_min_notional,
            "market_max_notional": market_max_notional,
            "permission_sets": permission_sets,
            "max_asset_limits": {},
        }

    def my_filters(self) -> dict[str, Any]:
        """Fetch account-specific symbol/asset filters, including MAX_ASSET."""
        return self._request("GET", "/api/v3/myFilters", {"symbol": SYMBOL}, signed=True)

    def klines(self, interval: str, limit: int = 120) -> list[list[Any]]:
        rows = self._request("GET", "/api/v3/klines", {"symbol": SYMBOL, "interval": interval, "limit": limit})
        return [[int(r[0]), float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[5])] for r in rows]

    def ticker_price(self) -> Decimal:
        data = self._request("GET", "/api/v3/ticker/price", {"symbol": SYMBOL})
        return Decimal(str(data["price"]))

    def account(self) -> dict[str, Any]:
        return self._request("GET", "/api/v3/account", {"omitZeroBalances": "true"}, signed=True)

    def free_balance(self, account: dict[str, Any], asset: str) -> Decimal:
        for row in account.get("balances", []):
            if row.get("asset") == asset:
                return Decimal(str(row.get("free", "0")))
        return Decimal("0")

    def open_orders(self) -> list[dict[str, Any]]:
        return self._request("GET", "/api/v3/openOrders", {"symbol": SYMBOL}, signed=True)

    def open_oco_lists(self) -> list[dict[str, Any]]:
        # Binance.US returns all open OCO lists; this endpoint does not accept a symbol parameter.
        return self._request("GET", "/api/v3/openOrderList", {}, signed=True)

    def test_market_buy(self, quote_amount: Decimal) -> None:
        self._request("POST", "/api/v3/order/test", {
            "symbol": SYMBOL, "side": "BUY", "type": "MARKET",
            "quoteOrderQty": format(quote_amount, "f"), "newOrderRespType": "FULL",
        }, signed=True)

    def market_buy(self, quote_amount: Decimal, client_order_id: str) -> dict[str, Any]:
        return self._request("POST", "/api/v3/order", {
            "symbol": SYMBOL, "side": "BUY", "type": "MARKET",
            "quoteOrderQty": format(quote_amount, "f"),
            "newClientOrderId": client_order_id, "newOrderRespType": "FULL",
        }, signed=True)

    def market_sell(self, quantity: Decimal, client_order_id: str) -> dict[str, Any]:
        if self.rules:
            quantity = floor_to_step(quantity, self.rules.get("market_step_size", self.rules["step_size"]))
            minimum = self.rules.get("market_min_qty", self.rules["min_qty"])
            maximum = self.rules.get("market_max_qty", Decimal("0"))
            if quantity <= 0 or quantity < minimum:
                raise RuntimeError("Quantidade abaixo do MARKET_LOT_SIZE mínimo para venda de emergência.")
            if maximum > 0 and quantity > maximum:
                raise RuntimeError("Quantidade acima do MARKET_LOT_SIZE máximo para venda de emergência.")
        return self._request("POST", "/api/v3/order", {
            "symbol": SYMBOL, "side": "SELL", "type": "MARKET",
            "quantity": format(quantity, "f"),
            "newClientOrderId": client_order_id, "newOrderRespType": "FULL",
        }, signed=True)

    def get_order(self, client_order_id: str) -> dict[str, Any]:
        return self._request("GET", "/api/v3/order", {"symbol": SYMBOL, "origClientOrderId": client_order_id}, signed=True)

    def create_oco_sell(self, quantity: Decimal, target_price: Decimal,
                        stop_price: Decimal, list_client_order_id: str) -> dict[str, Any]:
        # Binance.US OCO: take-profit limit and stop-market orders are exchange hosted.
        return self._request("POST", "/api/v3/order/oco", {
            "symbol": SYMBOL, "side": "SELL", "quantity": format(quantity, "f"),
            "price": format(target_price, "f"), "stopPrice": format(stop_price, "f"),
            "listClientOrderId": list_client_order_id, "newOrderRespType": "FULL",
        }, signed=True)

    def get_oco(self, list_client_order_id: str) -> dict[str, Any]:
        return self._request("GET", "/api/v3/orderList", {"origClientOrderId": list_client_order_id}, signed=True)

    def cancel_oco(self, list_client_order_id: str) -> dict[str, Any]:
        return self._request("DELETE", "/api/v3/orderList", {
            "origClientOrderId": list_client_order_id,
        }, signed=True)

    def get_order_by_id(self, order_id: int) -> dict[str, Any]:
        return self._request("GET", "/api/v3/order", {"symbol": SYMBOL, "orderId": order_id}, signed=True)

    def my_trades(self, order_id: int) -> list[dict[str, Any]]:
        return self._request("GET", "/api/v3/myTrades", {"symbol": SYMBOL, "orderId": order_id, "limit": 1000}, signed=True)

    # Adapter methods used by the existing read-only dashboard.
    def fetch_ticker(self, _symbol: str) -> dict[str, Any]:
        return {"last": float(self.ticker_price())}

    def fetch_balance(self) -> dict[str, Any]:
        account = self.account()
        return {
            "USD": {"free": float(self.free_balance(account, "USD"))},
            "BTC": {"free": float(self.free_balance(account, "BTC"))},
        }


def floor_to_step(value: Decimal, step: Decimal) -> Decimal:
    if step <= 0:
        raise ValueError("step must be positive")
    return (value / step).to_integral_value(rounding=ROUND_DOWN) * step


def ceil_to_step(value: Decimal, step: Decimal) -> Decimal:
    if step <= 0:
        raise ValueError("step must be positive")
    return (value / step).to_integral_value(rounding=ROUND_UP) * step


def init_db() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH, timeout=30)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=FULL")
    con.execute("CREATE TABLE IF NOT EXISTS live_state (id INTEGER PRIMARY KEY CHECK(id=1), payload TEXT NOT NULL)")
    con.execute("CREATE TABLE IF NOT EXISTS live_events (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, kind TEXT NOT NULL, payload TEXT NOT NULL)")
    con.execute(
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
    con.execute(
        "CREATE INDEX IF NOT EXISTS idx_tradingview_alerts_status "
        "ON tradingview_alerts(status, id)"
    )
    initial = {
        "position": None, "pending_entry": None, "daily_pnl": 0.0,
        "day": datetime.now(timezone.utc).date().isoformat(), "halted": False,
        "halt_reason": "", "setup_required": False, "last_bar": 0,
        "last_signal": "HOLD", "last_error": "",
    }
    con.execute("INSERT OR IGNORE INTO live_state(id,payload) VALUES(1,?)", (json.dumps(initial),))
    con.commit()
    return con


def load_state(con: sqlite3.Connection) -> dict[str, Any]:
    row = con.execute("SELECT payload FROM live_state WHERE id=1").fetchone()
    return json.loads(row[0]) if row else {}


def save_state(con: sqlite3.Connection, state: dict[str, Any]) -> None:
    """Persist worker state without overwriting a concurrently updated PAPER ledger."""
    # Existing callers may already have an implicit SQLite transaction open.
    # Start an immediate write transaction only when this function owns the transaction.
    if not con.in_transaction:
        con.execute("BEGIN IMMEDIATE")
    try:
        row = con.execute("SELECT payload FROM live_state WHERE id=1").fetchone()
        current = json.loads(row[0]) if row else {}
        state_to_save = dict(state)
        if "paper_ledger" in current:
            state_to_save["paper_ledger"] = current["paper_ledger"]
        con.execute(
            "UPDATE live_state SET payload=? WHERE id=1",
            (json.dumps(state_to_save, separators=(",", ":")),),
        )
        # Preserve the historical save_state contract: flush any pending caller writes too.
        con.commit()
    except Exception:
        con.rollback()
        raise


def add_event(con: sqlite3.Connection, kind: str, payload: dict[str, Any]) -> None:
    con.execute("INSERT INTO live_events(ts,kind,payload) VALUES(?,?,?)", (
        datetime.now(timezone.utc).isoformat(), kind, json.dumps(payload, separators=(",", ":"))
    ))
    con.commit()


def recent_trade_memory(con: sqlite3.Connection, limit: int = 20) -> list[dict[str, Any]]:
    rows = con.execute(
        "SELECT payload FROM live_events WHERE kind IN ('LIVE_SELL','PAPER_SELL') ORDER BY id DESC LIMIT ?",
        (limit,),
    ).fetchall()
    fields = (
        "entry_price", "stop", "target", "setup_type", "daily_bias",
        "confluence_score", "net_pnl", "reason",
    )
    return [
        {key: event[key] for key in fields if key in event}
        for (payload,) in reversed(rows)
        for event in (json.loads(payload),)
    ]


def candle_pattern_summary(candles: list[list[Any]]) -> dict[str, Any]:
    if not candles:
        return {"patterns": []}
    candle = candles[-1]
    open_price, high, low, close = (float(candle[i]) for i in (1, 2, 3, 4))
    candle_range = high - low
    body = abs(close - open_price)
    upper_wick = high - max(open_price, close)
    lower_wick = min(open_price, close) - low
    patterns = []
    if candle_range > 0 and body <= candle_range * 0.1:
        patterns.append("DOJI")
    if body > 0 and lower_wick >= body * 2 and upper_wick <= body:
        patterns.append("HAMMER_SHAPE")
    if body > 0 and upper_wick >= body * 2 and lower_wick <= body:
        patterns.append("SHOOTING_STAR_SHAPE")
    if len(candles) >= 2:
        previous = candles[-2]
        previous_open, previous_close = float(previous[1]), float(previous[4])
        if (close > open_price and previous_close < previous_open
                and open_price <= previous_close and close >= previous_open):
            patterns.append("BULLISH_ENGULFING")
        if (close < open_price and previous_close > previous_open
                and open_price >= previous_close and close <= previous_open):
            patterns.append("BEARISH_ENGULFING")
    return {
        "open": open_price, "high": high, "low": low, "close": close,
        "volume": float(candle[5]),
        "body_ratio": body / candle_range if candle_range > 0 else 0.0,
        "upper_wick_ratio": upper_wick / candle_range if candle_range > 0 else 0.0,
        "lower_wick_ratio": lower_wick / candle_range if candle_range > 0 else 0.0,
        "patterns": patterns,
    }


def _average_true_range(candles: list[list[Any]], period: int = 14) -> float:
    if len(candles) < period + 1:
        return 0.0
    ranges = []
    for index in range(len(candles) - period, len(candles)):
        current, previous = candles[index], candles[index - 1]
        high, low, previous_close = float(current[2]), float(current[3]), float(previous[4])
        ranges.append(max(high - low, abs(high - previous_close), abs(low - previous_close)))
    return sum(ranges) / period


def autonomous_entry_plan(analysis: dict[str, Any],
                          closed_5m: list[list[Any]]) -> dict[str, Any] | None:
    if not closed_5m:
        return None
    entry = float(closed_5m[-1][4])
    atr = _average_true_range(closed_5m)
    if entry <= 0 or atr <= 0:
        return None
    recent_low = min(float(candle[3]) for candle in closed_5m[-8:])
    stop = recent_low - 0.2 * atr
    risk = entry - stop
    if stop <= 0 or risk <= 0:
        return None
    target = entry + 2 * risk
    return {
        "signal": "BUY", "reason": "Entrada autônoma aprovada pela IA.",
        "setup_type": "AI_AUTONOMOUS", "entry_price": entry,
        "stop_price": stop, "target_price": target,
        "risk_distance": risk, "reward_distance": target - entry,
        "reward_risk": 2.0, "atr14": atr,
        "fair_price": analysis.get("poc") or analysis.get("vwap") or entry,
        "daily_bias": analysis.get("daily_bias", ""),
        "confluence_score": analysis.get("confluence_score"),
        "trading_date": analysis.get("trading_date", ""),
    }


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def day_rollover(state: dict[str, Any]) -> None:
    today = utc_now().date().isoformat()
    if state.get("day") != today:
        state["day"] = today
        state["daily_pnl"] = 0.0
        if state.get("halted") and "Limite diário de perda" in str(state.get("halt_reason", "")):
            state["halted"] = False
            state["halt_reason"] = ""


def trade_fee_quote(trades: list[dict[str, Any]], reference_price: Decimal,
                    api: BinanceUS) -> Decimal:
    total = Decimal("0")
    for trade in trades:
        fee = Decimal(str(trade.get("commission", "0") or "0"))
        asset = str(trade.get("commissionAsset", "USD"))
        if asset == "USD":
            total += fee
        elif asset == "BTC":
            total += fee * reference_price
        elif fee:
            try:
                fee_ticker = api._request("GET", "/api/v3/ticker/price", {"symbol": asset + "USD"})
                total += fee * Decimal(str(fee_ticker["price"]))
            except Exception:
                log.warning("Não foi possível converter taxa paga em %s para USD; PnL pode não incluir esta taxa.", asset)
    return total


def order_fill_summary(api: BinanceUS, order: dict[str, Any]) -> dict[str, Decimal]:
    order_id = int(order["orderId"])
    trades = api.my_trades(order_id)
    # FULL order responses include fills; use them if the account-trades endpoint
    # has not indexed this execution yet.
    if not trades and order.get("fills"):
        trades = []
        for fill in order["fills"]:
            fill_qty = Decimal(str(fill.get("qty", "0")))
            fill_price = Decimal(str(fill.get("price", "0")))
            trades.append({
                "qty": str(fill_qty),
                "quoteQty": str(fill_qty * fill_price),
                "commission": fill.get("commission", "0"),
                "commissionAsset": fill.get("commissionAsset", "USD"),
            })
    qty = Decimal(str(order.get("executedQty", "0") or "0"))
    quote = Decimal(str(order.get("cummulativeQuoteQty", "0") or "0"))
    if trades:
        qty = sum((Decimal(str(t.get("qty", "0"))) for t in trades), Decimal("0"))
        quote = sum((Decimal(str(t.get("quoteQty", "0"))) for t in trades), Decimal("0"))
    avg = quote / qty if qty > 0 else Decimal("0")
    fee_quote = trade_fee_quote(trades, avg, api) if trades else Decimal("0")
    fee_base = sum((Decimal(str(t.get("commission", "0"))) for t in trades
                    if t.get("commissionAsset") == "BTC"), Decimal("0")) if trades else Decimal("0")
    return {"qty": qty, "quote": quote, "average": avg, "fee_quote": fee_quote, "fee_base": fee_base}


def get_oco_or_none(api: BinanceUS, client_id: str) -> dict[str, Any] | None:
    try:
        return api.get_oco(client_id)
    except BinanceAPIError as exc:
        if isinstance(exc.payload, dict) and exc.payload.get("code") == -2013:
            return None
        raise


def attach_protection(api: BinanceUS, con: sqlite3.Connection,
                      state: dict[str, Any], pending: dict[str, Any],
                      rules: dict[str, Any],
                      buy_order_override: dict[str, Any] | None = None) -> None:
    buy_order = buy_order_override or api.get_order(pending["buy_client_id"])
    executed = Decimal(str(buy_order.get("executedQty", "0") or "0"))
    if buy_order.get("status") not in ("FILLED", "PARTIALLY_FILLED") and executed <= 0:
        if buy_order.get("status") in ("CANCELED", "REJECTED", "EXPIRED"):
            state["pending_entry"] = None
            add_event(con, "BUY_NOT_FILLED", {"status": buy_order.get("status"), "client_id": pending["buy_client_id"]})
            save_state(con, state)
        return

    # Count a trading day only after an exchange-confirmed fill. A rejected or
    # canceled attempt must not consume the user's daily entry allowance.
    state["traded_date_utc"] = str(pending.get("trading_date", pending.get("session_id", "")))
    save_state(con, state)
    summary = order_fill_summary(api, buy_order)
    net_qty = floor_to_step(summary["qty"] - summary["fee_base"], rules["step_size"])
    if net_qty < rules["min_qty"] or net_qty <= 0:
        state["halted"] = True
        state["halt_reason"] = "Compra executada, mas quantidade líquida insuficiente para proteção OCO. Revisão manual necessária."
        state["pending_entry"] = None
        save_state(con, state)
        add_event(con, "PROTECTION_FAILED", {"reason": state["halt_reason"], "order_id": buy_order.get("orderId")})
        return

    entry_price = summary["average"]
    # Keep the strategy's fixed opening-range target and structural stop; only
    # round them to the market's live tick-size after the actual fill is known.
    target = ceil_to_step(Decimal(str(pending["target_price"])), rules["tick_size"])
    stop = floor_to_step(Decimal(str(pending["stop_price"])), rules["tick_size"])
    last_price = api.ticker_price()

    if stop <= 0 or stop >= last_price or target <= last_price:
        log.error("Preço já atravessou nível de proteção; enviando venda de emergência.")
        panic_id = "panic-" + uuid.uuid4().hex[:20]
        try:
            sale = api.market_sell(net_qty, panic_id)
            sale_summary = order_fill_summary(api, sale)
            pnl = sale_summary["quote"] - sale_summary["fee_quote"] - summary["quote"] - summary["fee_quote"]
            state["daily_pnl"] = float(Decimal(str(state.get("daily_pnl", 0))) + pnl)
            state["pending_entry"] = None
            add_event(con, "EMERGENCY_SELL", {"order_id": sale.get("orderId"), "net_pnl": float(pnl), "reason": "Stop/target crossed before OCO"})
        except Exception as exc:
            state["halted"] = True
            state["halt_reason"] = "Não foi possível proteger/vender a posição após compra: " + str(exc)[:300]
            add_event(con, "CRITICAL_UNPROTECTED_POSITION", {"reason": state["halt_reason"], "qty": format(net_qty, "f")})
        save_state(con, state)
        return

    oco_id = pending["oco_client_id"]
    oco = get_oco_or_none(api, oco_id)
    if oco is None:
        try:
            oco = api.create_oco_sell(net_qty, target, stop, oco_id)
        except requests.RequestException:
            oco = get_oco_or_none(api, oco_id)
            if oco is None:
                raise
        except BinanceAPIError:
            oco = get_oco_or_none(api, oco_id)
            if oco is None:
                panic_id = "panic-" + uuid.uuid4().hex[:20]
                sale = api.market_sell(net_qty, panic_id)
                sale_summary = order_fill_summary(api, sale)
                pnl = sale_summary["quote"] - sale_summary["fee_quote"] - summary["quote"] - summary["fee_quote"]
                state["daily_pnl"] = float(Decimal(str(state.get("daily_pnl", 0))) + pnl)
                state["pending_entry"] = None
                add_event(con, "EMERGENCY_SELL", {"order_id": sale.get("orderId"), "net_pnl": float(pnl), "reason": "OCO rejected"})
                save_state(con, state)
                return

    orders = oco.get("orders", [])
    if not oco.get("orderListId") or len(orders) < 2:
        raise RuntimeError("Binance.US não confirmou as duas pernas da OCO; estado mantido para reconciliação.")
    state["position"] = {
        "entry": float(entry_price), "qty": float(net_qty),
        "quoteCost": float(summary["quote"]), "entry_fee_quote": float(summary["fee_quote"]),
        "entry_order_id": int(buy_order["orderId"]),
        "entry_client_id": pending["buy_client_id"],
        "oco_list_id": int(oco["orderListId"]),
        "oco_client_id": oco_id,
        "oco_order_ids": [int(x["orderId"]) for x in orders],
        "stop": float(stop), "target": float(target),
        "fair_price": float(pending.get("fair_price", 0)),
        "session_id": pending.get("session_id", ""),
        "setup_type": pending.get("setup_type", ""),
        "strategy_id": pending.get("strategy_id", ""),
        "breakeven_trigger_price": pending.get("breakeven_trigger_price"),
        "breakeven_stop_price": pending.get("breakeven_stop_price"),
        "breakeven_active": False,
        "midline_exit_enabled": bool(pending.get("midline_exit_enabled", False)),
        "confluence_score": pending.get("confluence_score"),
        "opened_at": utc_now().isoformat(), "protection": "CONFIRMED",
        "protection_status": str(oco.get("listOrderStatus", "EXECUTING")),
    }
    state["pending_entry"] = None
    state["halted"] = False
    state["halt_reason"] = ""
    save_state(con, state)
    add_event(con, "PAPER_BUY_PROTECTED" if os.getenv("BOT_MODE", "paper").strip().lower() == "paper" else "LIVE_BUY_PROTECTED", {
        "price": float(entry_price), "qty": float(net_qty),
        "quoteCost": float(summary["quote"]), "stop": float(stop),
        "target": float(target), "oco_list_id": int(oco["orderListId"]),
    })
    execution_label = "PAPER" if os.getenv("BOT_MODE", "paper").strip().lower() == "paper" else "LIVE"
    log.info("Compra %s confirmada e OCO ativa: qty=%s stop=%s target=%s",
             execution_label, net_qty, stop, target)


def reconcile_position(api: BinanceUS, con: sqlite3.Connection,
                       state: dict[str, Any]) -> None:
    position = state.get("position")
    if not position:
        return
    oco = api.get_oco(position["oco_client_id"])
    status = str(oco.get("listOrderStatus", ""))
    position["protection_status"] = status
    if status == "EXECUTING":
        save_state(con, state)
        return
    if status not in ("ALL_DONE", "REJECT"):
        state["halted"] = True
        state["halt_reason"] = "Status OCO inesperado: " + status
        save_state(con, state)
        return

    order_reports = [api.get_order_by_id(int(oid)) for oid in position.get("oco_order_ids", [])]
    filled = [o for o in order_reports if Decimal(str(o.get("executedQty", "0") or "0")) > 0]
    sold = {"qty": Decimal("0"), "quote": Decimal("0"), "fee_quote": Decimal("0")}
    for sale_order in filled:
        summary = order_fill_summary(api, sale_order)
        sold["qty"] += summary["qty"]
        sold["quote"] += summary["quote"]
        sold["fee_quote"] += summary["fee_quote"]

    if sold["qty"] <= 0:
        state["halted"] = True
        state["halt_reason"] = "A OCO terminou sem venda confirmada; posição requer reconciliação manual."
        position["protection"] = "REVIEW_REQUIRED"
        save_state(con, state)
        add_event(con, "OCO_REVIEW_REQUIRED", {"oco_list_id": position["oco_list_id"], "status": status})
        return

    entry_quote = Decimal(str(position["quoteCost"]))
    entry_fee = Decimal(str(position.get("entry_fee_quote", 0)))
    pnl = sold["quote"] - sold["fee_quote"] - entry_quote - entry_fee
    residual = max(Decimal("0"), Decimal(str(position["qty"])) - sold["qty"])
    if residual > Decimal("0.00000001"):
        step = api.rules["step_size"] if api.rules else Decimal("0.00000001")
        residual = floor_to_step(residual, step)
        if residual > 0:
            try:
                emergency = api.market_sell(residual, "residual-" + uuid.uuid4().hex[:18])
                extra = order_fill_summary(api, emergency)
                pnl += extra["quote"] - extra["fee_quote"]
                add_event(con, "RESIDUAL_MARKET_SELL", {"qty": float(extra["qty"]), "quote": float(extra["quote"])})
            except Exception as exc:
                state["halted"] = True
                state["halt_reason"] = "OCO parcial e venda do saldo falhou: " + str(exc)[:250]
                save_state(con, state)
                add_event(con, "CRITICAL_RESIDUAL_POSITION", {"qty": format(residual, "f"), "reason": state["halt_reason"]})
                return

    state["daily_pnl"] = float(Decimal(str(state.get("daily_pnl", 0))) + pnl)
    trading_date = str(position.get("session_id", ""))
    state["position"] = None
    add_event(con, "PAPER_SELL" if os.getenv("BOT_MODE", "paper").strip().lower() == "paper" else "LIVE_SELL", {
        "price": float(sold["quote"] / sold["qty"]), "qty": float(sold["qty"]),
        "quote": float(sold["quote"]), "net_pnl": float(pnl),
        "reason": "OCO exit", "oco_list_id": position["oco_list_id"],
        "trading_date": trading_date,
        "entry_price": position.get("entry"), "stop": position.get("stop"),
        "target": position.get("target"), "setup_type": position.get("setup_type"),
        "daily_bias": position.get("daily_bias"),
        "confluence_score": position.get("confluence_score"),
    })
    if Decimal(str(state["daily_pnl"])) <= -MAX_DAILY_LOSS_USD:
        state["halted"] = True
        state["halt_reason"] = "Limite diário de perda atingido: $" + format(state["daily_pnl"], ".2f")
    save_state(con, state)
    log.info("OCO concluída. PnL realizado após taxas reportadas: %.4f USD", float(pnl))


def recover_pending(api: BinanceUS, con: sqlite3.Connection,
                    state: dict[str, Any], rules: dict[str, Any]) -> None:
    pending = state.get("pending_entry")
    if pending:
        attach_protection(api, con, state, pending, rules)


def maybe_enter(api: BinanceUS, con: sqlite3.Connection,
                state: dict[str, Any], rules: dict[str, Any],
                signal_data: dict[str, Any], bar: int,
                ai_authorized: bool = False) -> None:
    trading_date = str(signal_data.get("trading_date", ""))
    if not trading_date:
        return
    if not signal_data.get("allow_multiple_daily", False) and state.get("traded_date_utc") == trading_date:
        return
    if state.get("position") or state.get("pending_entry") or state.get("halted"):
        return
    paper_mode = os.getenv("BOT_MODE", "paper").strip().lower() == "paper"
    if not paper_mode and Decimal(str(state.get("daily_pnl", 0))) <= -MAX_DAILY_LOSS_USD:
        state["halted"] = True
        state["halt_reason"] = "Limite diário de perda atingido."
        save_state(con, state)
        return
    if signal_data.get("signal") != "BUY" or bar <= int(state.get("last_bar", 0)):
        return
    strategy_enabled = strategy_enabled_for_mode()
    if not strategy_enabled and (paper_mode or not ai_authorized):
        state["last_bar"] = bar
        state["last_signal"] = "BUY_BLOCKED_STRATEGY_DISABLED"
        save_state(con, state)
        add_event(con, "BUY_CANDIDATE_STRATEGY_DISABLED", {
            "mode": "PAPER" if paper_mode else "LIVE",
            "reason": "A estratégia está desabilitada para o modo de execução atual.",
            "confluence_score": signal_data.get("confluence_score"),
            "required_confluences": signal_data.get("required_confluences"),
            "diagnostics": signal_data.get("diagnostics"),
        })
        log.warning("BUY_CANDIDATE_STRATEGY_DISABLED | mode=%s", "PAPER" if paper_mode else "LIVE")
        return

    if api.open_orders() or api.open_oco_lists():
        state["halted"] = True
        state["halt_reason"] = "Há ordens abertas na Binance.US para esta conta; robô pausado para evitar conflito."
        save_state(con, state)
        add_event(con, "ENTRY_BLOCKED_OPEN_ORDERS", {"symbol": SYMBOL})
        return

    account = api.account()
    if account.get("canTrade") is False:
        state["halted"] = True
        state["halt_reason"] = "A chave/API não tem permissão de negociação Spot."
        save_state(con, state)
        return
    free_usd = api.free_balance(account, "USD")
    if paper_mode:
        daily_loss_pct = Decimal(os.getenv("MAX_DAILY_LOSS_PCT", "0.05"))
        dynamic_daily_limit = max(Decimal("1.00"), free_usd * daily_loss_pct)
        if Decimal(str(state.get("daily_pnl", 0))) <= -dynamic_daily_limit:
            state["halted"] = True
            state["halt_reason"] = "Trava diária de perda de PAPER atingida ($" + format(dynamic_daily_limit, ".2f") + ")."
            save_state(con, state)
            return

    entry_reference = Decimal(str(signal_data["entry_price"]))
    stop_reference = Decimal(str(signal_data["stop_price"]))
    stop_distance = entry_reference - stop_reference
    if entry_reference <= 0 or stop_distance <= 0:
        state["last_bar"] = bar
        state["last_signal"] = "BUY_BLOCKED_INVALID_RISK"
        save_state(con, state)
        return
    risk_fraction = stop_distance / entry_reference
    if paper_mode:
        alloc_pct = Decimal(os.getenv("COMPOUND_ALLOC_PCT", "0.95"))
        risk_pct = Decimal(os.getenv("RISK_PER_TRADE_PCT", "0.02"))
        if not (Decimal("0") < alloc_pct <= Decimal("1")) or not (Decimal("0") < risk_pct <= Decimal("1")):
            raise ValueError("COMPOUND_ALLOC_PCT e RISK_PER_TRADE_PCT devem estar entre 0 e 1.")
        risk_sized_notional = (free_usd * risk_pct) / risk_fraction
        budget = min(free_usd * alloc_pct, risk_sized_notional)
    else:
        risk_sized_notional = MAX_RISK_PER_TRADE_USD / risk_fraction
        budget = min(MAX_ORDER_USD, MAX_EXPOSURE_USD, risk_sized_notional, free_usd * Decimal("0.995"))
    # Respect account-specific MAX_ASSET filters returned by /api/v3/myFilters.
    asset_limits = rules.get("max_asset_limits", {})
    if asset_limits.get("USD") is not None:
        budget = min(budget, asset_limits["USD"])
    if asset_limits.get("BTC") is not None:
        budget = min(budget, asset_limits["BTC"] * entry_reference)
    if rules.get("market_max_notional") is not None:
        budget = min(budget, rules["market_max_notional"])
    if budget < rules["min_notional"] or budget <= 0:
        state["last_bar"] = bar
        state["last_signal"] = "BUY_BLOCKED_INSUFFICIENT_USD"
        save_state(con, state)
        add_event(con, "ENTRY_BLOCKED_BALANCE", {"free_usd": float(free_usd), "required_minimum": float(rules["min_notional"])})
        return

    try:
        api.test_market_buy(budget)
    except BinanceAPIError as exc:
        state["last_bar"] = bar
        state["last_error"] = "Validação da ordem rejeitada; nenhuma compra real enviada: " + str(exc)[:300]
        save_state(con, state)
        add_event(con, "ORDER_TEST_REJECTED", {"reason": str(exc)[:300], "quote_budget": float(budget)})
        return

    buy_id = "cbuy-" + uuid.uuid4().hex[:20]
    pending = {
        "buy_client_id": buy_id, "oco_client_id": "coco-" + uuid.uuid4().hex[:20],
        "quote_budget": float(budget), "atr14": float(signal_data["atr14"]),
        "risk_distance": float(signal_data["risk_distance"]),
        "reward_distance": float(signal_data["reward_distance"]),
        "stop_price": float(signal_data["stop_price"]),
        "target_price": float(signal_data["target_price"]),
        "fair_price": float(signal_data["fair_price"]),
        "session_id": trading_date,
        "trading_date": trading_date,
        "setup_type": str(signal_data["setup_type"]),
        "strategy_id": str(signal_data.get("strategy_id", "")),
        "breakeven_trigger_price": signal_data.get("breakeven_trigger_price"),
        "breakeven_stop_price": signal_data.get("breakeven_stop_price"),
        "midline_exit_enabled": bool(signal_data.get("midline_exit_enabled", False)),
        "allow_multiple_daily": bool(signal_data.get("allow_multiple_daily", False)),
        "daily_bias": str(signal_data.get("daily_bias", "")),
        "confluence_score": signal_data.get("confluence_score"),
        "signal_bar": bar, "created_at": utc_now().isoformat(),
    }
    state["pending_entry"] = pending
    state["last_bar"] = bar
    state["last_signal"] = "BUY_PENDING"
    save_state(con, state)  # durable intent before submitting the real order

    try:
        buy_response = api.market_buy(budget, buy_id)
    except requests.RequestException as exc:
        state["last_error"] = "Resultado da compra incerto; reconciliando por client order ID: " + str(exc)[:200]
        save_state(con, state)
        log.exception("Resultado da compra incerto; não será enviada outra ordem.")
        return
    except BinanceAPIError as exc:
        state["pending_entry"] = None
        state["last_error"] = str(exc)[:500]
        save_state(con, state)
        add_event(con, "BUY_REJECTED", {"reason": str(exc)[:500], "quote_budget": float(budget)})
        return
    attach_protection(api, con, state, pending, rules, buy_response)


def _ai_exit_review_required(con: sqlite3.Connection, state: dict[str, Any],
                             message: str, details: dict[str, Any]) -> None:
    state["halted"] = True
    state["halt_reason"] = message
    state["last_error"] = message
    pending = state.get("pending_ai_exit")
    if pending:
        pending["review_required"] = True
    save_state(con, state)
    add_event(con, "AI_EXIT_REVIEW_REQUIRED", {"reason": message, **details})
    log.error(message)


def recover_ai_exit(api: BinanceUS, con: sqlite3.Connection,
                    state: dict[str, Any], rules: dict[str, Any]) -> None:
    pending = state.get("pending_ai_exit")
    position = state.get("position")
    if not pending or not position or pending.get("review_required"):
        return

    oco = api.get_oco(position["oco_client_id"])
    status = str(oco.get("listOrderStatus", ""))
    if status == "EXECUTING":
        try:
            api.cancel_oco(position["oco_client_id"])
        except (BinanceAPIError, requests.RequestException) as exc:
            log.warning("Cancelamento OCO incerto; verificando status antes de sair (%s).",
                        type(exc).__name__)
        oco = api.get_oco(position["oco_client_id"])
        status = str(oco.get("listOrderStatus", ""))
    if status == "EXECUTING":
        state["last_error"] = "Aguardando confirmação do cancelamento da OCO antes da saída por mercado."
        save_state(con, state)
        return
    if status not in ("ALL_DONE", "REJECT"):
        _ai_exit_review_required(
            con, state, "Status OCO inesperado durante saída autônoma: " + status,
            {"oco_list_id": position.get("oco_list_id"), "status": status},
        )
        return

    state["halted"] = True
    state["halt_reason"] = "OCO cancelada; saída autônoma em andamento."
    save_state(con, state)
    sold = {"qty": Decimal("0"), "quote": Decimal("0"), "fee_quote": Decimal("0")}
    for order_id in position.get("oco_order_ids", []):
        order = api.get_order_by_id(int(order_id))
        if Decimal(str(order.get("executedQty", "0") or "0")) > 0:
            summary = order_fill_summary(api, order)
            sold["qty"] += summary["qty"]
            sold["quote"] += summary["quote"]
            sold["fee_quote"] += summary["fee_quote"]

    remaining = max(Decimal("0"), Decimal(str(position["qty"])) - sold["qty"])
    if remaining > Decimal("0.00000001"):
        try:
            market_exit = api.get_order(pending["client_order_id"])
        except BinanceAPIError as exc:
            if not (isinstance(exc.payload, dict) and exc.payload.get("code") == -2013):
                raise
            market_exit = None
        if market_exit is None:
            if pending.get("market_exit_submitted"):
                _ai_exit_review_required(
                    con, state, "Resultado da venda autônoma incerto; client order ID não encontrado.",
                    {"client_order_id": pending["client_order_id"]},
                )
                return
            free_btc = api.free_balance(api.account(), "BTC")
            sell_qty = floor_to_step(
                min(remaining, free_btc),
                rules.get("market_step_size", rules["step_size"]),
            )
            market_min = rules.get("market_min_qty", rules["min_qty"])
            if sell_qty < market_min or sell_qty <= 0:
                _ai_exit_review_required(
                    con, state, "Saldo BTC insuficiente para concluir a saída autônoma.",
                    {"remaining_qty": float(remaining), "free_btc": float(free_btc)},
                )
                return
            if sell_qty * api.ticker_price() < rules["min_notional"]:
                _ai_exit_review_required(
                    con, state, "Saldo restante abaixo do mínimo negociável após cancelamento da OCO.",
                    {"remaining_qty": float(remaining)},
                )
                return
            pending["market_exit_submitted"] = True
            pending["market_exit_qty"] = float(sell_qty)
            save_state(con, state)
            try:
                market_exit = api.market_sell(sell_qty, pending["client_order_id"])
            except requests.RequestException:
                state["last_error"] = "Resultado da venda autônoma incerto; reconciliação pelo client order ID pendente."
                save_state(con, state)
                log.exception("Resultado da venda autônoma incerto; não será enviada outra ordem.")
                return

        if Decimal(str(market_exit.get("executedQty", "0") or "0")) > 0:
            summary = order_fill_summary(api, market_exit)
            sold["qty"] += summary["qty"]
            sold["quote"] += summary["quote"]
            sold["fee_quote"] += summary["fee_quote"]

    original_qty = Decimal(str(position["qty"]))
    remaining = max(Decimal("0"), original_qty - sold["qty"])
    if remaining > Decimal("0.00000001"):
        _ai_exit_review_required(
            con, state, "Saída autônoma parcial; posição sem OCO requer revisão manual.",
            {"remaining_qty": float(remaining), "sold_qty": float(sold["qty"])},
        )
        return

    pnl = (sold["quote"] - sold["fee_quote"]
           - Decimal(str(position["quoteCost"]))
           - Decimal(str(position.get("entry_fee_quote", 0))))
    state["daily_pnl"] = float(Decimal(str(state.get("daily_pnl", 0))) + pnl)
    state["position"] = None
    state["pending_ai_exit"] = None
    state["halted"] = False
    state["halt_reason"] = ""
    state["last_signal"] = "AI_SELL_FILLED"
    add_event(con, "PAPER_SELL" if os.getenv("BOT_MODE", "paper").strip().lower() == "paper" else "LIVE_SELL", {
        "price": float(sold["quote"] / sold["qty"]) if sold["qty"] > 0 else 0,
        "qty": float(sold["qty"]), "quote": float(sold["quote"]),
        "net_pnl": float(pnl), "reason": "AI autonomous exit",
        "oco_list_id": position["oco_list_id"],
        "trading_date": str(position.get("session_id", "")),
        "entry_price": position.get("entry"), "stop": position.get("stop"),
        "target": position.get("target"), "setup_type": position.get("setup_type"),
        "daily_bias": position.get("daily_bias"),
        "confluence_score": position.get("confluence_score"),
    })
    if Decimal(str(state["daily_pnl"])) <= -MAX_DAILY_LOSS_USD:
        state["halted"] = True
        state["halt_reason"] = "Limite diário de perda atingido: $" + format(state["daily_pnl"], ".2f")
    save_state(con, state)
    log.info("AI_EXIT_FILLED | net_pnl=%.4f USD", float(pnl))


def request_ai_exit(api: BinanceUS, con: sqlite3.Connection,
                    state: dict[str, Any], bar: int, reason: str) -> None:
    position = state.get("position")
    if not position or state.get("pending_ai_exit"):
        return
    state["pending_ai_exit"] = {
        "client_order_id": "ai-exit-" + uuid.uuid4().hex[:18],
        "bar": bar, "reason": reason, "requested_at": utc_now().isoformat(),
    }
    save_state(con, state)
    add_event(con, "AI_EXIT_REQUESTED", {
        "bar": bar, "reason": reason, "oco_list_id": position["oco_list_id"],
    })
    recover_ai_exit(api, con, state, api.rules or {})


def recover_pine_breakeven_oco(api: BinanceUS, con: sqlite3.Connection,
                                  state: dict[str, Any], rules: dict[str, Any]) -> None:
    """Finish an OCO replacement after the Pine 1m breakeven trigger.

    The old OCO is canceled and verified before a new OCO is created. The
    replacement client ID is persisted first so a restart can safely discover
    an order that may have been accepted before a network timeout.
    """
    position = state.get("position")
    if not position:
        return
    pending = position.get("pending_breakeven_oco")
    if not pending:
        return

    old_oco = get_oco_or_none(api, position["oco_client_id"])
    if old_oco is None:
        state["halted"] = True
        state["halt_reason"] = "OCO original não encontrada durante ativação do breakeven."
        save_state(con, state)
        add_event(con, "PINE_BREAKEVEN_REVIEW_REQUIRED", {"reason": state["halt_reason"]})
        return
    status = str(old_oco.get("listOrderStatus", ""))
    if status == "EXECUTING":
        try:
            api.cancel_oco(position["oco_client_id"])
        except (BinanceAPIError, requests.RequestException) as exc:
            log.warning("Cancelamento da OCO para breakeven incerto (%s).", type(exc).__name__)
        old_oco = get_oco_or_none(api, position["oco_client_id"])
        status = str(old_oco.get("listOrderStatus", "")) if old_oco else ""
    if status == "EXECUTING":
        state["last_error"] = "Aguardando confirmação do cancelamento da OCO antes de mover o stop para entrada."
        save_state(con, state)
        return
    if status not in ("ALL_DONE", "REJECT"):
        state["halted"] = True
        state["halt_reason"] = "Status da OCO original inesperado ao mover stop para breakeven: " + status
        save_state(con, state)
        add_event(con, "PINE_BREAKEVEN_REVIEW_REQUIRED", {"reason": state["halt_reason"]})
        return

    # If either old OCO leg filled during cancellation, reconcile and close any
    # residual rather than creating a second sell order over an uncertain balance.
    old_orders = [api.get_order_by_id(int(oid)) for oid in position.get("oco_order_ids", [])]
    if any(Decimal(str(order.get("executedQty", "0") or "0")) > 0 for order in old_orders):
        position.pop("pending_breakeven_oco", None)
        reconcile_position(api, con, state)
        return

    new_client_id = str(pending["client_order_id"])
    new_oco = get_oco_or_none(api, new_client_id)
    if new_oco is None:
        try:
            new_oco = api.create_oco_sell(
                Decimal(str(position["qty"])),
                Decimal(str(pending["target_price"])),
                Decimal(str(pending["stop_price"])),
                new_client_id,
            )
        except requests.RequestException as exc:
            # Acceptance may be ambiguous; retry only after looking up this
            # exact list client ID on the next cycle.
            new_oco = get_oco_or_none(api, new_client_id)
            if new_oco is None:
                state["last_error"] = "Resultado da nova OCO de breakeven incerto; reconciliação pelo ID pendente: " + str(exc)[:180]
                save_state(con, state)
                return
        except BinanceAPIError as exc:
            new_oco = get_oco_or_none(api, new_client_id)
            if new_oco is None:
                state["last_error"] = "Nova OCO de breakeven rejeitada; posição será encerrada por segurança: " + str(exc)[:220]
                save_state(con, state)
                request_ai_exit(api, con, state, int(pending.get("bar", 0)), "Falha ao substituir OCO pelo stop de breakeven")
                return

    orders = new_oco.get("orders", []) if isinstance(new_oco, dict) else []
    if not new_oco or not new_oco.get("orderListId") or len(orders) < 2:
        state["halted"] = True
        state["halt_reason"] = "Binance.US não confirmou as duas pernas da OCO de breakeven."
        state["last_error"] = state["halt_reason"]
        save_state(con, state)
        add_event(con, "PINE_BREAKEVEN_REVIEW_REQUIRED", {"reason": state["halt_reason"]})
        return

    position["oco_list_id"] = int(new_oco["orderListId"])
    position["oco_client_id"] = new_client_id
    position["oco_order_ids"] = [int(order["orderId"]) for order in orders]
    position["stop"] = float(pending["stop_price"])
    position["target"] = float(pending["target_price"])
    position["breakeven_active"] = True
    position["pending_breakeven_oco"] = None
    position["protection"] = "CONFIRMED"
    position["protection_status"] = str(new_oco.get("listOrderStatus", "EXECUTING"))
    state["last_signal"] = "BREAKEVEN_PROTECTED"
    state["last_error"] = ""
    save_state(con, state)
    add_event(con, "PINE_BREAKEVEN_PROTECTED", {
        "stop": position["stop"], "target": position["target"],
        "oco_list_id": position["oco_list_id"], "bar": pending.get("bar"),
    })


def activate_pine_breakeven(api: BinanceUS, con: sqlite3.Connection,
                            state: dict[str, Any], rules: dict[str, Any],
                            bar: int) -> None:
    position = state.get("position")
    if (not position or position.get("strategy_id") != "BTC_1M_SPOT_BLUE_MIDLINE_15"
            or position.get("breakeven_active")
            or position.get("pending_breakeven_oco")):
        return
    entry = Decimal(str(position.get("breakeven_stop_price") or position["entry"]))
    stop = floor_to_step(entry, rules["tick_size"])
    target = ceil_to_step(Decimal(str(position["target"])), rules["tick_size"])
    market = api.ticker_price()
    if market <= stop or target <= market:
        request_ai_exit(
            api, con, state, bar,
            "Gatilho de breakeven atingido, mas o mercado já atravessou um nível da OCO; saída por segurança",
        )
        return

    position["pending_breakeven_oco"] = {
        "client_order_id": "beoco-" + uuid.uuid4().hex[:18],
        "stop_price": float(stop),
        "target_price": float(target),
        "bar": bar,
        "requested_at": utc_now().isoformat(),
    }
    save_state(con, state)
    add_event(con, "PINE_BREAKEVEN_REQUESTED", {
        "entry": float(entry), "stop": float(stop), "target": float(target), "bar": bar,
    })
    recover_pine_breakeven_oco(api, con, state, rules)


def manage_pine_position(api: BinanceUS, con: sqlite3.Connection,
                         state: dict[str, Any], rules: dict[str, Any],
                         analysis: dict[str, Any], bar: int) -> None:
    position = state.get("position")
    if not position or position.get("strategy_id") != "BTC_1M_SPOT_BLUE_MIDLINE_15":
        return
    if analysis.get("exit_signal") == "SELL":
        request_ai_exit(api, con, state, bar, analysis.get("reason", "Fechamento abaixo da Linha Azul de 15 candles"))
        return
    if analysis.get("breakeven_triggered") and not position.get("breakeven_active"):
        activate_pine_breakeven(api, con, state, rules, bar)


def maybe_ai_trade(api: BinanceUS, con: sqlite3.Connection,
                   state: dict[str, Any], rules: dict[str, Any],
                   analysis: dict[str, Any], candles: dict[str, list[list[Any]]],
                   bar: int, ai_gate: OpenAICompatibleTradeGate) -> None:
    if state.get("halted") or state.get("pending_entry") or state.get("pending_ai_exit"):
        return
    if bar <= int(state.get("last_ai_bar", 0)):
        return
    state["last_ai_bar"] = bar
    save_state(con, state)

    position = state.get("position")
    current_price = float(candles["5m"][-1][4])
    position_context = None
    if position:
        position_context = {
            "entry_price": position["entry"], "quantity_btc": position["qty"],
            "stop_price": position["stop"], "target_price": position["target"],
            "unrealized_return_fraction": (current_price - float(position["entry"])) / float(position["entry"]),
            "protection_status": position.get("protection_status"),
        }
    context = {
        "symbol": SYMBOL, "quote_asset": "USD", "current_price": current_price,
        "position": position_context,
        "risk_limits": {
            "max_order_usd": float(MAX_ORDER_USD),
            "max_exposure_usd": float(MAX_EXPOSURE_USD),
            "max_risk_per_trade_usd": float(MAX_RISK_PER_TRADE_USD),
            "max_daily_loss_usd": float(MAX_DAILY_LOSS_USD),
            "spot_only": True, "leverage_allowed": False,
        },
        "strategy_analysis": analysis,
        "candlesticks": {
            interval: {
                "recent_ohlcv": rows[-count:],
                "latest_pattern_summary": candle_pattern_summary(rows),
            }
            for interval, rows, count in (
                ("1m", candles["1m"], 30), ("5m", candles["5m"], 30),
                ("15m", candles["15m"], 24), ("1h", candles["1h"], 24),
                ("4h", candles["4h"], 24), ("1d", candles["1d"], 20),
                ("1w", candles["1w"], 12),
            )
        },
    }
    memory = recent_trade_memory(con)
    try:
        decision = ai_gate.decide(context, memory)
    except (requests.RequestException, RuntimeError, ValueError) as exc:
        message = f"Decisão autônoma indisponível; nenhuma ação executada ({type(exc).__name__})."
        state["last_error"] = message
        save_state(con, state)
        add_event(con, "AI_AUTONOMOUS_ERROR", {"bar": bar, "error": message})
        log.error(message)
        return

    action = decision["decision"]
    allowed = {"HOLD", "SELL"} if position else {"BUY", "HOLD"}
    add_event(con, "AI_AUTONOMOUS_DECISION", {
        "bar": bar, "decision": action, "reason": decision["reason"],
        "model": ai_gate.model, "memory_count": len(memory),
        "timeframes": list(context["candlesticks"]),
    })
    if action not in allowed:
        state["last_signal"] = "AI_ACTION_NOT_ALLOWED"
        state["last_error"] = "A IA solicitou uma ação incompatível com o estado da posição."
        save_state(con, state)
        return
    state["last_error"] = ""
    state["last_signal"] = action
    save_state(con, state)

    if action == "SELL":
        request_ai_exit(api, con, state, bar, decision["reason"])
    elif action == "BUY":
        plan = autonomous_entry_plan(analysis, candles["5m"])
        if plan is None:
            state["last_signal"] = "AI_BUY_BLOCKED_NO_RISK_PLAN"
            state["last_error"] = "Não foi possível calcular stop/target seguros para a entrada autônoma."
            save_state(con, state)
            add_event(con, "AI_BUY_BLOCKED_NO_RISK_PLAN", {"bar": bar})
            return
        maybe_enter(api, con, state, rules, plan, bar, ai_authorized=True)


def set_setup_state(con: sqlite3.Connection, message: str) -> None:
    state = load_state(con)
    state["setup_required"] = True
    state["halted"] = True
    state["halt_reason"] = message
    state["last_error"] = message
    save_state(con, state)
    add_event(con, "SETUP_REQUIRED", {"message": message})


def validate_account_trading_permission(account: dict[str, Any]) -> None:
    """Validate account trading availability without confusing it with API-key withdrawal scope.

    Binance.US /api/v3/account returns canWithdraw as an account capability flag.
    It does not report whether this API key has the Withdrawals permission enabled.
    This worker never calls wallet/withdrawal endpoints; actual trade permission is
    verified by canTrade and by the signed test-order endpoint before each entry.
    """
    if account.get("canTrade") is False:
        raise RuntimeError(
            "A Binance.US indica canTrade=false. Ative somente a permissão de Spot Trading da API."
        )


def fetch_closed_candles(api: BinanceUS) -> dict[str, list[list[Any]]]:
    """Fetch only 1m candles required by the selected Pine strategy."""
    # 50 requested rows leaves 49 closed candles after excluding the open candle;
    # enough for EMA21, RSI14, ATR14, SMA20 and the 15-candle Blue Line.
    return {"1m": api.klines("1m", 50)[:-1]}


def pending_tradingview_alerts(con: sqlite3.Connection, limit: int = 20) -> list[dict[str, Any]]:
    """Return unprocessed, authenticated TradingView BUY intents."""
    rows = con.execute(
        """
        SELECT id, event_id, action, symbol, price, bar_time_ms, received_at
        FROM tradingview_alerts
        WHERE status='PENDING'
        ORDER BY id ASC
        LIMIT ?
        """,
        (limit,),
    ).fetchall()
    return [
        {
            "id": row[0], "event_id": row[1], "action": row[2], "symbol": row[3],
            "price": float(row[4]), "bar_time_ms": int(row[5]), "received_at": float(row[6]),
        }
        for row in rows
    ]


def update_tradingview_alert(
    con: sqlite3.Connection,
    alert_id: int,
    status: str,
    result: str,
) -> None:
    con.execute(
        "UPDATE tradingview_alerts SET status=?, result=? WHERE id=? AND status='PENDING'",
        (status, str(result)[:500], alert_id),
    )
    con.commit()


def build_live_pine_signal(scalp: dict[str, Any], scalp_bar: int) -> dict[str, Any] | None:
    """Map one locally confirmed Pine BUY candle to the protected live executor format."""
    plan = scalp.get("plan")
    required = (
        "reference_entry", "initial_stop", "take_profit", "atr",
        "risk_distance", "reward_distance", "reward_risk",
        "mid_line", "breakeven_trigger_price",
    )
    if scalp.get("signal") != "BUY" or not isinstance(plan, dict):
        return None
    if any(key not in plan or plan[key] is None for key in required):
        return None

    trading_date = datetime.fromtimestamp(scalp_bar / 1000.0, tz=timezone.utc).date().isoformat()
    return {
        "signal": "BUY",
        "entry_price": plan["reference_entry"],
        "stop_price": plan["initial_stop"],
        "target_price": plan["take_profit"],
        "atr14": plan["atr"],
        "risk_distance": plan["risk_distance"],
        "reward_distance": plan["reward_distance"],
        "reward_risk": plan["reward_risk"],
        "fair_price": plan["mid_line"],
        "trading_date": trading_date,
        "setup_type": "PINE_BLUE_MIDLINE_15",
        "strategy_id": "BTC_1M_SPOT_BLUE_MIDLINE_15",
        "breakeven_trigger_price": plan["breakeven_trigger_price"],
        "breakeven_stop_price": plan["reference_entry"],
        "midline_exit_enabled": False,
        "allow_multiple_daily": True,
    }


def execute_local_pine_buy(
    api: BinanceUS,
    con: sqlite3.Connection,
    rules: dict[str, Any],
    scalp: dict[str, Any],
    scalp_bar: int,
) -> bool:
    """Execute a confirmed local Pine BUY without requiring a TradingView webhook."""
    live_signal = build_live_pine_signal(scalp, scalp_bar)
    if live_signal is None:
        return False

    state = load_state(con)
    # A webhook handled earlier in this cycle may already have submitted the same entry.
    # Never send a second order when a position, pending entry, or safety halt exists.
    if state.get("position") or state.get("pending_entry") or state.get("halted"):
        return False

    maybe_enter(api, con, state, rules, live_signal, scalp_bar)
    log.info("PINE_LOCAL_BUY_HANDOFF | bar=%s | strategy=%s",
             scalp_bar, live_signal["strategy_id"])
    return True


def process_pending_tradingview_alerts(
    api: BinanceUS,
    con: sqlite3.Connection,
    state: dict[str, Any],
    rules: dict[str, Any],
    scalp: dict[str, Any],
    scalp_bar: int,
) -> None:
    """Only route a webhook BUY through the existing Pine-validated OCO order engine."""
    alerts = pending_tradingview_alerts(con)
    if not alerts:
        return

    now = time.time()
    for alert in alerts:
        alert_id = alert["id"]
        if now - alert["received_at"] > 180:
            update_tradingview_alert(con, alert_id, "EXPIRED", "Alerta venceu antes de ser processado.")
            continue
        if alert["action"] != "buy" or alert["symbol"] != "BTCUSD":
            update_tradingview_alert(con, alert_id, "REJECTED", "Apenas BUY BTCUSD é aceito pelo motor Pine.")
            continue
        if alert["bar_time_ms"] < scalp_bar:
            update_tradingview_alert(con, alert_id, "REJECTED_STALE_BAR", "O candle do alerta já não é o último candle fechado.")
            continue
        if alert["bar_time_ms"] > scalp_bar:
            # Public candle data may be a few seconds behind the webhook. Keep it queued.
            continue
        if state.get("position") or state.get("pending_entry"):
            update_tradingview_alert(con, alert_id, "REJECTED_POSITION_OPEN", "Já existe posição ou entrada pendente.")
            continue
        if state.get("halted"):
            update_tradingview_alert(con, alert_id, "REJECTED_BOT_HALTED", "O robô está pausado por segurança.")
            continue
        if not strategy_enabled_for_mode():
            mode_name = "PAPER_STRATEGY_ENABLED" if os.getenv("BOT_MODE", "paper").strip().lower() == "paper" else "LIVE_STRATEGY_ENABLED"
            update_tradingview_alert(con, alert_id, "REJECTED_STRATEGY_DISABLED", f"{mode_name} não está habilitado.")
            continue
        if scalp.get("signal") != "BUY" or not scalp.get("plan"):
            update_tradingview_alert(
                con, alert_id, "REJECTED_PINE_MISMATCH",
                "O motor local não confirmou a mesma condição de compra da estratégia Pine.",
            )
            continue
        pine_close = float(scalp.get("close") or 0.0)
        if pine_close <= 0 or abs(alert["price"] - pine_close) / pine_close > 0.005:
            update_tradingview_alert(
                con, alert_id, "REJECTED_PRICE_MISMATCH",
                "Preço do alerta difere mais de 0,5% do candle Binance.US validado.",
            )
            continue

        live_signal = build_live_pine_signal(scalp, scalp_bar)
        if live_signal is None:
            update_tradingview_alert(
                con, alert_id, "REJECTED_PINE_MISMATCH",
                "O plano local de entrada Pine está incompleto ou inválido.",
            )
            continue
        maybe_enter(api, con, state, rules, live_signal, scalp_bar)
        state = load_state(con)
        position = state.get("position") or {}
        pending = state.get("pending_entry") or {}
        strategy_id = "BTC_1M_SPOT_BLUE_MIDLINE_15"
        if position.get("strategy_id") == strategy_id or pending.get("strategy_id") == strategy_id:
            update_tradingview_alert(
                con, alert_id, "ORDER_SUBMITTED",
                "Alerta validado pelo Pine local e encaminhado ao executor Binance.US com proteção OCO.",
            )
            add_event(con, "TRADINGVIEW_BUY_VALIDATED", {
                "event_id": alert["event_id"], "bar_time_ms": scalp_bar,
            })
        elif int(state.get("last_bar", 0)) >= scalp_bar:
            update_tradingview_alert(
                con, alert_id, "PROCESSED_NO_ORDER",
                state.get("last_signal") or "A entrada foi bloqueada pelos limites do executor.",
            )
        # If the order engine did not consume the candle yet, leave this alert pending
        # so transient exchange/account checks can be retried without creating a new order.


def main(*, serve_dashboard: bool = True) -> None:
    mode = os.getenv("BOT_MODE", "paper").strip().lower()
    if mode not in ("paper", "live"):
        raise RuntimeError("BOT_MODE deve ser exatamente 'paper' ou 'live'.")
    if mode == "live":
        if os.getenv("DRY_RUN", "false").lower() in ("true", "1", "yes", "on"):
            raise RuntimeError("DRY_RUN está ligado. Serviço live bloqueado por segurança.")

    con = init_db()
    state = load_state(con)
    day_rollover(state)

    if mode == "paper":
        # PAPER uses public market-data GETs only. Every order is simulated locally.
        public_market = BinanceUS("", "")
        public_market.sync_time()
        rules = public_market.exchange_info()
        from paper_broker import PaperSimBroker
        api = PaperSimBroker(
            con,
            public_market,
            initial_cash=Decimal(os.getenv("PAPER_INITIAL_CASH", "20.00")),
            fee_rate=Decimal(os.getenv("PAPER_FEE_RATE", "0.001")),
        )
        api.rules = rules
        state = load_state(con)
        log.info(
            "CryptoBot AI PAPER online | %s | initial_cash=$%s | fee_rate=%s | strategy_enabled=%s",
            SYMBOL, os.getenv("PAPER_INITIAL_CASH", "20.00"),
            os.getenv("PAPER_FEE_RATE", "0.001"), strategy_enabled_for_mode(),
        )
    else:
        api_key = os.getenv("BINANCEUS_API_KEY", "").strip()
        api_secret = os.getenv("BINANCEUS_API_SECRET", "").strip()
        live_enabled = os.getenv("LIVE_TRADING_ENABLED", "false").lower() in ("true", "1", "yes", "on")

        if not api_key or not api_secret:
            msg = "Aguardando BINANCEUS_API_KEY e BINANCEUS_API_SECRET no Railway. Nenhuma ordem será enviada."
            set_setup_state(con, msg)
            public_api = BinanceUS("", "")
            dashboard = start_dashboard(con, public_api) if serve_dashboard else None
            log.warning(msg)
            while not stop_event.wait(30):
                pass
            if dashboard is not None:
                dashboard.shutdown()
            con.close()
            return
        if not live_enabled:
            msg = "Credenciais presentes, mas LIVE_TRADING_ENABLED não está true. Nenhuma ordem será enviada."
            set_setup_state(con, msg)
            public_api = BinanceUS("", "")
            dashboard = start_dashboard(con, public_api) if serve_dashboard else None
            log.warning(msg)
            while not stop_event.wait(30):
                pass
            if dashboard is not None:
                dashboard.shutdown()
            con.close()
            return

        api = BinanceUS(api_key, api_secret)
        api.sync_time()
        rules = api.exchange_info()
        api.rules = rules
        account = api.account()
        validate_account_trading_permission(account)

        # Binance.US permission sets are checked when the account publishes them.
        account_permissions = set(account.get("permissions") or [])
        permission_sets = rules.get("permission_sets") or []
        if account_permissions and any(
            group and not (set(group) & account_permissions) for group in permission_sets
        ):
            raise RuntimeError("As permissões desta conta não satisfazem permissionSets exigidos para BTC/USD.")

        account_filters = api.my_filters()
        asset_limits: dict[str, Decimal] = {}
        for filter_item in account_filters.get("assetFilters", []) if isinstance(account_filters, dict) else []:
            if filter_item.get("filterType") == "MAX_ASSET":
                asset = str(filter_item.get("asset", "")).upper()
                limit = filter_item.get("limit")
                if asset and limit is not None:
                    asset_limits[asset] = Decimal(str(limit))
        rules["max_asset_limits"] = asset_limits

    was_setup_required = bool(state.get("setup_required"))
    state["setup_required"] = False
    # Reaching this point means signed Binance.US startup checks passed; clear stale setup errors.
    state["last_error"] = ""
    if was_setup_required and not state.get("position") and not state.get("pending_entry"):
        state["halted"] = False
        state["halt_reason"] = ""
    save_state(con, state)

    dashboard = start_dashboard(con, api) if serve_dashboard else None
    start_event = "BOT_STARTED_PAPER" if mode == "paper" else "BOT_STARTED_LIVE"
    log.info(
        "CryptoBot AI %s online | %s | strategy_enabled=%s | poll=%ss",
        mode.upper(), SYMBOL, strategy_enabled_for_mode(), POLL_SECONDS,
    )
    add_event(con, start_event, {
        "symbol": SYMBOL, "mode": mode.upper(),
        "initial_cash": float(Decimal(os.getenv("PAPER_INITIAL_CASH", "20.00"))) if mode == "paper" else None,
        "fee_rate": float(Decimal(os.getenv("PAPER_FEE_RATE", "0.001"))) if mode == "paper" else None,
    })

    try:
        state = load_state(con)
        if state.get("pending_ai_exit"):
            recover_ai_exit(api, con, state, rules)
        elif state.get("pending_entry"):
            recover_pending(api, con, state, rules)
        state = load_state(con)
        if state.get("position") and not state.get("pending_ai_exit"):
            if state["position"].get("pending_breakeven_oco"):
                recover_pine_breakeven_oco(api, con, state, rules)
            else:
                reconcile_position(api, con, state)

        while not stop_event.is_set():
            cycle_started = time.monotonic()
            try:
                state = load_state(con)
                log.info("CYCLE_STARTED | symbol=%s | halted=%s | has_position=%s | pending_entry=%s",
                         SYMBOL, bool(state.get("halted")), bool(state.get("position")),
                         bool(state.get("pending_entry")))
                day_rollover(state)
                if state.get("pending_ai_exit"):
                    recover_ai_exit(api, con, state, rules)
                elif state.get("pending_entry"):
                    recover_pending(api, con, state, rules)
                state = load_state(con)
                if state.get("position") and not state.get("pending_ai_exit"):
                    if state["position"].get("pending_breakeven_oco"):
                        recover_pine_breakeven_oco(api, con, state, rules)
                    else:
                        reconcile_position(api, con, state)
                state = load_state(con)
                can_analyze = (
                    not state.get("pending_entry")
                    and not state.get("pending_ai_exit")
                )
                if can_analyze:
                    candle_data = fetch_closed_candles(api)
                    # The webhook is only an entry transport. The worker recalculates
                    # the exact local Pine rules before any BUY can reach maybe_enter().
                    closed1m = candle_data.get("1m", [])
                    if closed1m:
                        scalp_bar = int(closed1m[-1][0])
                        has_pending_webhook = bool(pending_tradingview_alerts(con, limit=1))
                        is_new_bar = scalp_bar > int(state.get("last_pine_scalping_bar", 0))
                        if is_new_bar or has_pending_webhook:
                            current_position = state.get("position")
                            scalp = analyze_pine_scalping(closed1m, position=current_position)
                            if mode == "paper":
                                scalp["execution_mode"] = "PAPER_ENABLED" if strategy_enabled_for_mode() else "PAPER_SHADOW_ONLY"
                            else:
                                scalp["execution_mode"] = "LIVE_ENABLED" if LIVE_STRATEGY_ENABLED else "SHADOW_ONLY"
                            if current_position:
                                scalp["active_stop"] = current_position.get("stop")
                                scalp["active_target"] = current_position.get("target")
                                scalp["breakeven_active"] = bool(current_position.get("breakeven_active"))

                            if is_new_bar:
                                state["pine_scalping_candidate"] = scalp
                                state["last_pine_scalping_bar"] = scalp_bar
                                state["last_signal"] = scalp.get("signal", "HOLD")
                                state["strategy_reason"] = scalp.get("reason", "")
                                add_event(con, "PINE_SCALPING_CANDIDATE", scalp)
                                save_state(con, state)
                                log.info(
                                    "PINE_BLUE_MIDLINE | mode=%s | interval=1m | signal=%s | ready=%s | strategy_enabled=%s | reason=%s",
                                    mode.upper(), scalp.get("signal"), scalp.get("ready"), strategy_enabled_for_mode(), scalp.get("reason"),
                                )

                                if current_position:
                                    manage_pine_position(api, con, state, rules, scalp, scalp_bar)

                            if has_pending_webhook:
                                process_pending_tradingview_alerts(
                                    api, con, load_state(con), rules, scalp, scalp_bar
                                )

                            # TradingView is an optional alert transport, not a required
                            # dependency. A locally confirmed BUY must also reach the
                            # same guarded Binance.US/OCO executor.
                            if is_new_bar and scalp.get("signal") == "BUY":
                                execute_local_pine_buy(api, con, rules, scalp, scalp_bar)
                state = load_state(con)
                state["last_cycle_at"] = utc_now().isoformat()
                save_state(con, state)
                log.info("CYCLE_COMPLETED | elapsed_seconds=%.2f | last_signal=%s | halted=%s | last_error=%s",
                         time.monotonic() - cycle_started, state.get("last_signal"),
                         bool(state.get("halted")), state.get("last_error", ""))
            except requests.RequestException as exc:
                state = load_state(con)
                state["last_error"] = "Falha de rede; ciclo será repetido sem reenviar ordens pendentes: " + str(exc)[:250]
                save_state(con, state)
                log.exception("Falha de rede no ciclo.")
            except Exception as exc:
                state = load_state(con)
                state["last_error"] = str(exc)[:500]
                if state.get("position") or state.get("pending_entry") or state.get("pending_ai_exit"):
                    state["halted"] = True
                    state["halt_reason"] = "Erro durante reconciliação/gestão de posição; OCO deve ser verificada: " + str(exc)[:250]
                save_state(con, state)
                log.exception("CYCLE_FAILED | elapsed_seconds=%.2f | halted=%s",
                              time.monotonic() - cycle_started, bool(state.get("halted")))
            stop_event.wait(POLL_SECONDS)
    finally:
        if dashboard is not None:
            dashboard.shutdown()
        con.close()


if __name__ == "__main__":
    main()
