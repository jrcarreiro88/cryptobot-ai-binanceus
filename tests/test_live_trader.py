import hashlib
import hmac
import unittest
from decimal import Decimal
from unittest.mock import Mock, patch

from live_trader import (
    BinanceUS, floor_to_step, ceil_to_step, validate_account_trading_permission
)

class DecimalRuleTests(unittest.TestCase):
    def test_floor_quantity_to_exchange_step(self):
        self.assertEqual(floor_to_step(Decimal("0.00123456"), Decimal("0.00001")), Decimal("0.00123"))

    def test_round_target_up_to_tick(self):
        self.assertEqual(ceil_to_step(Decimal("102.001"), Decimal("0.01")), Decimal("102.01"))

    def test_round_stop_down_to_tick(self):
        self.assertEqual(floor_to_step(Decimal("98.009"), Decimal("0.01")), Decimal("98.00"))

    def test_invalid_step_rejected(self):
        with self.assertRaises(ValueError):
            floor_to_step(Decimal("1"), Decimal("0"))

class AccountPermissionTests(unittest.TestCase):
    def test_account_can_withdraw_flag_does_not_block_spot_bot(self):
        # Binance.US canWithdraw in /api/v3/account describes account capability,
        # not the permission scope granted to this API key.
        validate_account_trading_permission({"canTrade": True, "canWithdraw": True})

    def test_account_without_trading_permission_is_blocked(self):
        with self.assertRaisesRegex(RuntimeError, "canTrade=false"):
            validate_account_trading_permission({"canTrade": False, "canWithdraw": False})


class BinanceRequestCompatibilityTests(unittest.TestCase):
    def test_signed_post_uses_the_exact_percent_encoded_payload_for_hmac(self):
        api = BinanceUS("test-api-key", "test-secret")
        response = Mock()
        response.ok = True
        response.json.return_value = {"status": "ok"}
        api.session.request = Mock(return_value=response)

        with patch("live_trader.time.time", return_value=1700000000):
            result = api._request(
                "POST", "/api/v3/order",
                {"symbol": "BTC USD", "newClientOrderId": "bot+test"},
                signed=True,
            )

        self.assertEqual(result, {"status": "ok"})
        args, kwargs = api.session.request.call_args
        self.assertEqual(args[0], "POST")
        body = kwargs["data"]
        payload, signature = body.rsplit("&signature=", 1)
        expected = hmac.new(b"test-secret", payload.encode(), hashlib.sha256).hexdigest()
        self.assertEqual(signature, expected)
        self.assertIn("symbol=BTC+USD", payload)
        self.assertIn("newClientOrderId=bot%2Btest", payload)
        self.assertEqual(kwargs["headers"]["Content-Type"], "application/x-www-form-urlencoded")

    def test_exchange_info_reads_current_permission_sets_and_market_buy_flags(self):
        api = BinanceUS("key", "secret")
        api._request = Mock(return_value={
            "symbols": [{
                "symbol": "BTCUSD", "baseAsset": "BTC", "quoteAsset": "USD",
                "status": "TRADING", "isSpotTradingAllowed": True,
                "quoteOrderQtyMarketAllowed": True,
                "permissionSets": [["SPOT"], ["TRD_GRP_004"]],
                "filters": [
                    {"filterType": "PRICE_FILTER", "tickSize": "0.01"},
                    {"filterType": "LOT_SIZE", "stepSize": "0.00001", "minQty": "0.00001"},
                    {"filterType": "MARKET_LOT_SIZE", "stepSize": "0.000001", "minQty": "0.000001"},
                    {"filterType": "NOTIONAL", "minNotional": "1", "applyMinToMarket": True,
                     "maxNotional": "100000", "applyMaxToMarket": True},
                ],
            }]
        })
        rules = api.exchange_info()
        self.assertEqual(rules["permission_sets"], [["SPOT"], ["TRD_GRP_004"]])
        self.assertEqual(rules["min_notional"], Decimal("1"))
        self.assertEqual(rules["market_max_notional"], Decimal("100000"))
        self.assertEqual(rules["step_size"], Decimal("0.00001"))

    def test_wrong_market_pair_is_rejected(self):
        api = BinanceUS("key", "secret")
        api._request = Mock(return_value={
            "symbols": [{
                "symbol": "BTCUSDT", "baseAsset": "BTC", "quoteAsset": "USDT",
                "status": "TRADING", "isSpotTradingAllowed": True,
                "quoteOrderQtyMarketAllowed": True, "filters": [],
            }]
        })
        with self.assertRaisesRegex(RuntimeError, "Par inesperado"):
            api.exchange_info()

class MarketFilterSemanticsTests(unittest.TestCase):
    def test_notional_minimum_is_ignored_for_market_when_flag_is_false(self):
        api = BinanceUS("key", "secret")
        api._request = Mock(return_value={"symbols": [{
            "symbol": "BTCUSD", "baseAsset": "BTC", "quoteAsset": "USD",
            "status": "TRADING", "isSpotTradingAllowed": True,
            "quoteOrderQtyMarketAllowed": True,
            "filters": [
                {"filterType": "PRICE_FILTER", "tickSize": "0.01"},
                {"filterType": "LOT_SIZE", "stepSize": "0.00001", "minQty": "0.00001"},
                {"filterType": "MARKET_LOT_SIZE", "stepSize": "0.000001", "minQty": "0.000001"},
                {"filterType": "MIN_NOTIONAL", "minNotional": "10", "applyToMarket": False},
            ],
        }]})
        rules=api.exchange_info()
        self.assertEqual(rules["min_notional"],Decimal("0"))
        self.assertEqual(rules["market_step_size"],Decimal("0.000001"))

    def test_market_quote_order_support_must_be_explicit(self):
        api=BinanceUS("key","secret")
        api._request=Mock(return_value={"symbols":[{
            "symbol":"BTCUSD","baseAsset":"BTC","quoteAsset":"USD","status":"TRADING",
            "isSpotTradingAllowed":True,"filters":[
                {"filterType":"PRICE_FILTER","tickSize":"0.01"},
                {"filterType":"LOT_SIZE","stepSize":"0.00001"},
            ],
        }]})
        with self.assertRaisesRegex(RuntimeError,"quoteOrderQty"):
            api.exchange_info()


class IntradayStrategyDiagnosticsTests(unittest.TestCase):
    def test_strategy_returns_per_condition_diagnostics_even_when_holding(self):
        from neo_wilder_strategy import analyze
        def candles(n, step, base):
            out=[]
            for i in range(n):
                ts=1700000000000+i*step
                close=base+((i%17)-8)*0.8
                op=close-0.25
                out.append([ts,op,close+0.6,close-0.6,close,10.0+i%5])
            return out
        result=analyze(candles(300,300000,42000),candles(120,900000,42000),
                       candles(100,86400000,42000))
        self.assertIn(result["signal"],("BUY","HOLD"))
        self.assertIn("diagnostics",result)
        for key in ("daily_sma50","market_structure","liquidity_sweep","poc","vwap","order_block","bullish_reversal_5m"):
            self.assertIn(key,result["diagnostics"])
        self.assertIn("confluences",result)


if __name__ == "__main__":
    unittest.main()
