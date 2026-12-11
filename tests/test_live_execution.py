import json
import sqlite3
import unittest

from live_execution import BinanceUSLive, LiveExecutionError


class FakeBinanceUS:
    def __init__(self, partial=False, usd=20.0, can_trade=True, fail_oco=False):
        self.partial = partial
        self.usd = usd
        self.btc = 1.0
        self.can_trade = can_trade
        self.fail_oco = fail_oco
        self.order = None
        self.oco_params = None
        self.oco_id = 76
        self.trade_rows = {}
        self.deleted = False
        self.oco = {
            "orderListId": 77, "listOrderStatus": "EXECUTING",
            "orders": [{"orderId": 801}, {"orderId": 802}],
            "orderReports": [
                {"orderId": 801, "status": "NEW"},
                {"orderId": 802, "status": "NEW"}
            ]
        }

    def privateGetAccount(self, params):
        return {"canTrade": self.can_trade}

    def fetch_balance(self):
        return {"USD": {"free": self.usd}, "BTC": {"free": self.btc}}

    def fetch_trading_fee(self, symbol):
        return {"maker": 0.001, "taker": 0.001}

    def market(self, symbol):
        return {"limits": {"cost": {"min": 1.0}}}

    def fetch_order_book(self, symbol, limit=50):
        return {"asks": [[100.0, 1.0]], "bids": [[99.9, 1.0]]}

    def amount_to_precision(self, symbol, amount):
        return f"{float(amount):.6f}"

    def cost_to_precision(self, symbol, cost):
        return f"{float(cost):.2f}"

    def price_to_precision(self, symbol, price):
        return f"{float(price):.2f}"

    def privatePostOrderTest(self, params):
        return {}

    def privatePostOrder(self, params):
        if params["side"] == "SELL":
            quote = float(params["quoteOrderQty"])
            qty = quote / 100.0
            self.btc -= qty
            self.usd += quote
            self.order = {
                "orderId": 499, "clientOrderId": params["newClientOrderId"],
                "status": "FILLED", "executedQty": str(qty),
                "cummulativeQuoteQty": str(quote),
                "fills": [{"price": "100", "qty": str(qty),
                           "quoteQty": str(quote), "commission": "0",
                           "commissionAsset": "USD"}]
            }
            return self.order
        qty = 0.1 if not self.partial else 0.04
        self.order = {
            "orderId": 501, "clientOrderId": params["newClientOrderId"],
            "status": "PARTIALLY_FILLED" if self.partial else "FILLED",
            "executedQty": str(qty), "cummulativeQuoteQty": str(qty * 100),
            "fills": [{"price": "100", "qty": str(qty),
                       "quoteQty": str(qty * 100), "commission": "0.0001",
                       "commissionAsset": "BTC"}]
        }
        return self.order

    def privateDeleteOrder(self, params):
        self.deleted = True
        self.order["status"] = "CANCELED"
        return self.order

    def privateGetOrder(self, params):
        order_id = params.get("orderId")
        if order_id == 801:
            return {"orderId": 801, "status": "CANCELED"}
        if order_id == 802:
            return {"orderId": 802, "status": "FILLED"}
        return self.order

    def fetch_ticker(self, symbol):
        return {"last": 100.0}

    def privatePostOrderOco(self, params):
        self.oco_params = params
        if self.fail_oco:
            raise RuntimeError("simulated OCO rejection")
        self.oco_id += 1
        self.oco = {"orderListId": self.oco_id, "listOrderStatus": "EXECUTING",
                    "orders": [{"orderId": 801}, {"orderId": 802}],
                    "orderReports": [{"orderId": 801, "status": "NEW"},
                                     {"orderId": 802, "status": "NEW"}]}
        return self.oco

    def privateGetOrderList(self, params):
        return self.oco

    def privateGetOpenOrderList(self, params):
        return []

    def privateGetMyTrades(self, params):
        if params.get("orderId") in self.trade_rows:
            return self.trade_rows[params["orderId"]]
        if params.get("orderId") == 802:
            return [{"quoteQty": "10.3896", "qty": "0.0999", "price": "104",
                     "commission": "0.01", "commissionAsset": "USD"}]
        return []


class LiveExecutionTests(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(":memory:")
        self.exchange = FakeBinanceUS()
        self.live = BinanceUSLive(self.exchange, self.con)

    def tearDown(self):
        self.con.close()

    def test_market_buy_is_followed_by_exchange_hosted_oco(self):
        result = self.live.enter(atr_value=2.0, bar=12345)
        self.assertEqual(result, "LIVE_BUY_PROTECTED")
        state = self.live._state()
        self.assertEqual(state["position"]["protection"], "CONFIRMED")
        self.assertEqual(state["position"]["orderListId"], 77)
        self.assertEqual(self.exchange.oco_params["side"], "SELL")
        self.assertNotIn("stopLimitPrice", self.exchange.oco_params)
        self.assertEqual(float(self.exchange.oco_params["quantity"]), 0.0999)

    def test_partial_fill_cancels_remainder_then_protects_filled_quantity(self):
        self.exchange.partial = True
        result = self.live.enter(atr_value=2.0, bar=12346)
        self.assertEqual(result, "LIVE_BUY_PROTECTED")
        self.assertTrue(self.exchange.deleted)
        self.assertAlmostEqual(float(self.exchange.oco_params["quantity"]), 0.0399, places=6)

    def test_uses_existing_usd_without_converting_btc(self):
        self.exchange.usd = 9.5
        before_btc = self.exchange.btc
        result = self.live.preflight(10.0)
        self.assertAlmostEqual(result["quote_usd"], 9.49, places=6)
        self.assertEqual(self.exchange.btc, before_btc)
        self.assertIsNone(self.exchange.order)

    def test_btc_funding_converts_only_the_quote_shortfall(self):
        self.exchange.usd = 0.0
        before_btc = self.exchange.btc
        result = self.live.preflight(10.0)
        self.assertGreaterEqual(self.exchange.usd, 10.0)
        self.assertLessEqual(result["quote_usd"], 10.0)
        self.assertLess(self.exchange.btc, before_btc)
        self.assertGreater(self.exchange.btc, 0.0)

    def test_restart_reconciles_exchange_hosted_oco(self):
        self.live.enter(atr_value=2.0, bar=12348)
        restarted = BinanceUSLive(self.exchange, self.con)
        self.assertEqual(restarted.reconcile(), "PROTECTED")

    def test_partial_fill_intent_is_recovered_after_restart(self):
        self.exchange.partial = True
        state = self.live._state()
        state["intent"] = {
            "clientOrderId": "BTCDTBUYRECOVERY", "bar": 12349,
            "quote": 10.0, "atr": 2.0, "fee_rate": 0.001
        }
        self.live._save(state)
        self.exchange.order = {
            "orderId": 501, "clientOrderId": "BTCDTBUYRECOVERY",
            "status": "PARTIALLY_FILLED", "executedQty": "0.04",
            "cummulativeQuoteQty": "4.0",
            "fills": [{"price": "100", "qty": "0.04", "quoteQty": "4.0",
                       "commission": "0.0001", "commissionAsset": "BTC"}]
        }
        self.assertEqual(self.live.reconcile(), "LIVE_BUY_PROTECTED")
        self.assertTrue(self.exchange.deleted)
        self.assertEqual(self.live._state()["position"]["protection"], "CONFIRMED")

    def test_partial_oco_exit_reprotects_remaining_btc(self):
        self.live.enter(atr_value=2.0, bar=12351)
        self.exchange.oco = {
            "orderListId": 77, "listOrderStatus": "ALL_DONE",
            "orders": [{"orderId": 801}, {"orderId": 802}]
        }
        self.exchange.trade_rows[802] = [{
            "quoteQty": "4.16", "qty": "0.04", "price": "104",
            "commission": "0.00004", "commissionAsset": "BTC"
        }]
        self.assertEqual(self.live.reconcile(), "PARTIAL_EXIT_REPROTECTED")
        pos = self.live._state()["position"]
        self.assertAlmostEqual(pos["qty"], 0.05986, places=6)
        self.assertEqual(pos["protection"], "CONFIRMED")
        self.assertNotEqual(pos["orderListId"], 77)

    def test_oco_completion_reconciles_actual_net_proceeds(self):
        self.live.enter(atr_value=2.0, bar=12350)
        self.exchange.oco = {
            "orderListId": 77, "listOrderStatus": "ALL_DONE",
            "orders": [{"orderId": 801}, {"orderId": 802}]
        }
        self.assertEqual(self.live.reconcile(), "EXITED")
        state = self.live._state()
        self.assertIsNone(state["position"])
        self.assertAlmostEqual(state["daily_pnl"], 0.3796, places=6)

    def test_missing_trade_permission_fails_closed(self):
        self.exchange.can_trade = False
        with self.assertRaises(LiveExecutionError):
            self.live.preflight(10.0)

    def test_insufficient_usd_and_btc_fails_without_order(self):
        self.exchange.usd = 0.0
        self.exchange.btc = 0.0
        with self.assertRaises(LiveExecutionError):
            self.live.preflight(10.0)
        self.assertFalse(self.exchange.deleted)
        self.assertIsNone(self.exchange.oco_params)

    def test_unconfirmed_oco_halts_bot_and_keeps_position_record(self):
        self.exchange.fail_oco = True
        with self.assertRaises(LiveExecutionError):
            self.live.enter(atr_value=2.0, bar=12347)
        state = self.live._state()
        self.assertTrue(state["halted"])
        self.assertIsNotNone(state["position"])
        self.assertEqual(state["position"]["protection"], "UNKNOWN")


if __name__ == "__main__":
    unittest.main()
