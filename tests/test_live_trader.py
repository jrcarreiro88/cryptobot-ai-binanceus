import hashlib
import hmac
import unittest
from decimal import Decimal
from unittest.mock import Mock, patch

from live_trader import (BinanceUS, floor_to_step, ceil_to_step,\n                          validate_account_trading_permission)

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
                    {"filterType": "NOTIONAL", "minNotional": "1"},
                ],
            }]
        })
        rules = api.exchange_info()
        self.assertEqual(rules["permission_sets"], [["SPOT"], ["TRD_GRP_004"]])
        self.assertEqual(rules["min_notional"], Decimal("1"))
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


if __name__ == "__main__":
    unittest.main()
