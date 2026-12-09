import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import bot
import live_execution


class FakeExchange:
    def __init__(self, usd=100.0, btc=0.0, price=50000.0):
        self.free = {"USD": usd, "BTC": btc}
        self.total = dict(self.free)
        self.price = price
        self.order_calls = 0

    def fetch_balance(self):
        return {"free": dict(self.free), "total": dict(self.total)}

    def market(self, symbol):
        return {"id": "BTCUSD", "limits": {"cost": {"min": 1.0}}}

    def fetch_ticker(self, symbol):
        return {"last": self.price}

    def create_order(self, *args, **kwargs):
        self.order_calls += 1
        raise AssertionError("A real order must not be sent by this test.")


class LiveRiskGuardTests(unittest.TestCase):
    def test_order_cap_never_exceeds_five_usd(self):
        with patch.dict(os.environ, {"MAX_POSITION_USD": "99"}):
            self.assertEqual(
                live_execution._configured_cap("MAX_POSITION_USD", live_execution.HARD_MAX_ORDER_USD),
                5.0,
            )

    def test_daily_loss_cap_is_fixed_at_ten_usd(self):
        with patch.dict(os.environ, {"DAILY_LOSS_LIMIT_USD": "99"}):
            self.assertEqual(
                live_execution._configured_cap("DAILY_LOSS_LIMIT_USD", live_execution.HARD_DAILY_LOSS_LIMIT_USD),
                10.0,
            )

    def test_sell_does_not_touch_untracked_account_btc(self):
        with tempfile.TemporaryDirectory() as directory:
            state_path = Path(directory) / "live_state.json"
            state_path.write_text(json.dumps({"positions": {}, "pending_order": None}))
            exchange = FakeExchange(usd=0.0, btc=0.0005)
            with patch.object(live_execution, "STATE", state_path), patch.dict(
                os.environ,
                {
                    "LIVE_TRADING": "true",
                    "MAX_POSITION_USD": "5",
                    "MAX_TOTAL_EXPOSURE_USD": "25",
                },
            ):
                live_execution.process_signal(exchange, "BTC/USD", "SELL", 50000.0)
            self.assertEqual(exchange.order_calls, 0)

    def test_buy_is_blocked_after_ten_dollar_daily_loss(self):
        with tempfile.TemporaryDirectory() as directory:
            state_path = Path(directory) / "live_state.json"
            today = datetime.now(timezone.utc).date().isoformat()
            state_path.write_text(
                json.dumps(
                    {
                        "day": today,
                        "day_start_equity": 1000.0,
                        "positions": {},
                        "pending_order": None,
                    }
                )
            )
            exchange = FakeExchange(usd=989.0, btc=0.0)
            with patch.object(live_execution, "STATE", state_path), patch.dict(
                os.environ,
                {
                    "LIVE_TRADING": "true",
                    "MAX_POSITION_USD": "5",
                    "MAX_TOTAL_EXPOSURE_USD": "25",
                    "DAILY_LOSS_LIMIT_USD": "10",
                },
            ):
                live_execution.process_signal(exchange, "BTC/USD", "BUY", 50000.0)
            self.assertEqual(exchange.order_calls, 0)


    def test_real_money_build_refuses_paper_or_disabled_live_mode(self):
        with self.assertRaises(RuntimeError):
            bot.assert_live_money_config(False, False, ["BTC/USD"], "binanceus")
        with self.assertRaises(RuntimeError):
            bot.assert_live_money_config(True, True, ["BTC/USD"], "binanceus")

    def test_real_money_build_is_restricted_to_binanceus_btc_usd(self):
        bot.assert_live_money_config(True, False, ["BTC/USD"], "binanceus")
        with self.assertRaises(RuntimeError):
            bot.assert_live_money_config(True, False, ["ETH/USD"], "binanceus")
        with self.assertRaises(RuntimeError):
            bot.assert_live_money_config(True, False, ["BTC/USD"], "binance")

    def test_trade_permission_check_uses_non_executing_test_endpoint_without_btc_balance(self):
        class PermissionExchange:
            def __init__(self):
                self.request_args = None
                self.real_order_calls = 0
            def fetch_ticker(self, symbol):
                return {"ask": 50000.0, "last": 49999.0}
            def market(self, symbol):
                return {"id": "BTCUSD", "limits": {"cost": {"min": 1.0}}}
            def price_to_precision(self, symbol, price):
                return f"{price:.2f}"
            def amount_to_precision(self, symbol, amount):
                return f"{amount:.6f}"
            def request(self, path, api, method, params):
                self.request_args = (path, api, method, params)
                return {}
            def create_order(self, *args, **kwargs):
                self.real_order_calls += 1
                raise AssertionError("Permission validation must never create a real order.")
        exchange = PermissionExchange()
        self.assertTrue(live_execution.validate_trade_permission(exchange))
        path, api, method, params = exchange.request_args
        self.assertEqual((path, api, method), ("order/test", "private", "POST"))
        self.assertEqual(params["side"], "BUY")
        self.assertEqual(params["type"], "LIMIT")
        self.assertLessEqual(float(params["quantity"]) * float(params["price"]), 5.0)
        self.assertEqual(exchange.real_order_calls, 0)


if __name__ == "__main__":
    unittest.main()
