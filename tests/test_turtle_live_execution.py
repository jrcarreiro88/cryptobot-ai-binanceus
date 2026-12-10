import json
import tempfile
import unittest
from pathlib import Path

from turtle_live_execution import TurtleLiveExecutor


def market():
    return {
        "symbol": "BTC/USD", "id": "BTCUSD", "base": "BTC", "quote": "USD",
        "info": {
            "symbol": "BTCUSD", "status": "TRADING", "baseAsset": "BTC", "quoteAsset": "USD",
            "orderTypes": ["MARKET"], "isSpotTradingAllowed": True,
            "filters": [
                {"filterType": "MARKET_LOT_SIZE", "minQty": "0.000001", "maxQty": "100", "stepSize": "0.000001"},
                {"filterType": "MIN_NOTIONAL", "minNotional": "1", "applyToMarket": True},
                {"filterType": "PRICE_FILTER", "tickSize": "0.01"},
            ],
        },
    }


class FakeExchange:
    def __init__(self):
        self.orders = {}
        self.raise_on_create = False
        self.create_calls = 0

    def market(self, symbol):
        return market()

    def private_get_my_filters(self, params):
        return {
            "assetFilters": [{"filterType": "MAX_ASSET", "asset": "USD", "limit": "25"}],
            "symbolFilters": [], "exchangeFilters": [], "rateLimits": [],
        }

    def create_order(self, symbol, kind, side, amount, price, params):
        self.create_calls += 1
        if self.raise_on_create:
            raise TimeoutError("simulated network timeout")
        order = {
            "id": "order-1", "clientOrderId": params["newClientOrderId"],
            "symbol": symbol, "side": side, "status": "closed",
            "amount": amount, "filled": amount, "average": 50000,
            "fees": [{"cost": amount * 50000 * 0.001, "currency": "USD"}],
        }
        self.orders[params["newClientOrderId"]] = order
        return order

    def fetch_order(self, order_id, symbol, params):
        return self.orders.get(params["origClientOrderId"])


class TurtleLiveExecutorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = str(Path(self.tmp.name) / "turtle-live.json")
        self.exchange = FakeExchange()
        self.executor = TurtleLiveExecutor(self.exchange, self.path)

    def tearDown(self):
        self.tmp.cleanup()

    def test_persists_pending_before_timeout_and_blocks_new_order(self):
        self.exchange.raise_on_create = True
        with self.assertRaises(TimeoutError):
            self.executor.submit_market_order("buy", 0.0002, 50000, candle_id=123, intent={"action": "BUY"})
        saved = json.loads(Path(self.path).read_text())
        self.assertIsNotNone(saved["pending_order"])
        with self.assertRaises(RuntimeError):
            self.executor.submit_market_order("buy", 0.0002, 50000, candle_id=124, intent={"action": "BUY"})
        self.assertEqual(self.exchange.create_calls, 1)

    def test_successful_fill_updates_separate_inventory_and_cash(self):
        result = self.executor.submit_market_order("buy", 0.0002, 50000, candle_id=123, intent={"action": "BUY"})
        self.assertTrue(result["terminal"])
        self.assertAlmostEqual(self.executor.state["base_qty"], 0.0002)
        self.assertAlmostEqual(self.executor.state["quote_cash"], -10.01)
        self.assertIsNone(self.executor.state["pending_order"])

    def test_account_max_asset_filter_blocks_without_order(self):
        with self.assertRaisesRegex(RuntimeError, "MAX_ASSET"):
            self.executor.submit_market_order("buy", 0.0006, 50000, candle_id=123, intent={"action": "BUY"})
        self.assertEqual(self.exchange.create_calls, 0)
        self.assertIsNone(self.executor.state["pending_order"])

    def test_restart_keeps_ambiguous_order_pending(self):
        self.exchange.raise_on_create = True
        with self.assertRaises(TimeoutError):
            self.executor.submit_market_order("buy", 0.0002, 50000, candle_id=123, intent={"action": "BUY"})
        restarted = TurtleLiveExecutor(self.exchange, self.path)
        result = restarted.recover_pending()
        self.assertEqual(result["action"], "KEEP_PENDING")
        self.assertIsNotNone(restarted.state["pending_order"])

    def test_client_order_id_is_deterministic(self):
        a = TurtleLiveExecutor.client_order_id({"action": "BUY"}, 123)
        b = TurtleLiveExecutor.client_order_id({"action": "BUY"}, 123)
        self.assertEqual(a, b)
        self.assertLessEqual(len(a), 36)


if __name__ == "__main__":
    unittest.main()
