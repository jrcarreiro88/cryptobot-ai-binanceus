import unittest
from decimal import Decimal

from turtle_exchange_filters import extract_market_rules, validate_market_order


def sample_market():
    return {
        "symbol": "BTC/USD", "base": "BTC", "quote": "USD",
        "info": {
            "symbol": "BTCUSD", "status": "TRADING", "baseAsset": "BTC",
            "quoteAsset": "USD", "orderTypes": ["LIMIT", "MARKET"],
            "isSpotTradingAllowed": True,
            "filters": [
                {"filterType": "LOT_SIZE", "minQty": "0.000001", "maxQty": "100", "stepSize": "0.000001"},
                {"filterType": "MARKET_LOT_SIZE", "minQty": "0.000001", "maxQty": "50", "stepSize": "0.000001"},
                {"filterType": "MIN_NOTIONAL", "minNotional": "10", "applyToMarket": True},
                {"filterType": "NOTIONAL", "minNotional": "10", "applyMinToMarket": True,
                 "maxNotional": "1000000", "applyMaxToMarket": True},
            ],
        },
    }


class BinanceUsFilterTests(unittest.TestCase):
    def test_extracts_market_filters(self):
        rules = extract_market_rules(sample_market())
        self.assertEqual(rules["min_qty"], Decimal("0.000001"))
        self.assertEqual(rules["min_notional"], Decimal("10"))
        self.assertEqual(rules["max_notional"], Decimal("1000000"))

    def test_rounds_quantity_down_to_market_step(self):
        result = validate_market_order("0.0002099", "50000", sample_market())
        self.assertEqual(result["quantity"], Decimal("0.000209"))
        self.assertTrue(result["valid"])

    def test_blocks_below_market_min_notional(self):
        result = validate_market_order("0.0001", "50000", sample_market())
        self.assertFalse(result["valid"])
        self.assertIn("MIN_NOTIONAL", result["reasons"])

    def test_blocks_account_specific_max_asset(self):
        result = validate_market_order(
            "0.0002", "50000", sample_market(),
            [{"filterType": "MAX_ASSET", "asset": "USD", "limit": "9"}],
        )
        self.assertFalse(result["valid"])
        self.assertIn("MAX_ASSET", result["reasons"])

    def test_blocks_non_trading_symbol(self):
        market = sample_market()
        market["info"]["status"] = "HALT"
        result = validate_market_order("0.0002", "50000", market)
        self.assertFalse(result["valid"])
        self.assertIn("SYMBOL_NOT_TRADING", result["reasons"])


if __name__ == "__main__":
    unittest.main()
