import sys
import types
import unittest
from unittest.mock import patch

# ccxt is a runtime dependency; stub only the constructor for local unit tests
# when the package is not installed. The tested paper-order path never uses it.
try:
    import ccxt  # noqa: F401
except ImportError:
    sys.modules["ccxt"] = types.SimpleNamespace(binanceus=lambda *_args, **_kwargs: None)

import config
from turtle_bot import TurtleBot


class FakeExchange:
    def __init__(self):
        self.create_order_calls = []

    def amount_to_precision(self, _symbol, qty):
        return f"{qty:.8f}"

    def fetch_ticker(self, _symbol):
        return {"last": 50000.0}

    def create_order(self, *args, **kwargs):
        self.create_order_calls.append((args, kwargs))
        raise AssertionError("A DRY_RUN test must never submit an exchange order")


class TurtleBotSafetyTests(unittest.TestCase):
    def test_dry_run_buy_and_sell_never_call_create_order(self):
        bot = object.__new__(TurtleBot)
        bot.exchange = FakeExchange()
        with patch.object(config, "DRY_RUN", True):
            buy = bot.place_market("buy", 0.0001, "testbuy")
            sell = bot.place_market("sell", 0.0001, "testsell")
        self.assertTrue(buy["id"].startswith("dry-"))
        self.assertTrue(sell["id"].startswith("dry-"))
        self.assertEqual(bot.exchange.create_order_calls, [])

    def test_paper_wallet_debits_buy_and_credits_sell_with_fee(self):
        bot = object.__new__(TurtleBot)
        bot.state = {"paper_usd": 1000.0, "paper_btc": 0.0}
        with patch.object(config, "DRY_RUN", True), patch.object(config, "FEE_BUFFER", 0.003):
            bot._apply_paper_fill("buy", 0.1, 100.0)
            self.assertAlmostEqual(bot.state["paper_usd"], 989.97)
            self.assertAlmostEqual(bot.state["paper_btc"], 0.1)
            bot._apply_paper_fill("sell", 0.1, 110.0)
        self.assertAlmostEqual(bot.state["paper_usd"], 1000.937)
        self.assertAlmostEqual(bot.state["paper_btc"], 0.0)

    def test_balances_use_persisted_paper_wallet_not_real_account(self):
        bot = object.__new__(TurtleBot)
        bot.state = {"paper_usd": 321.0, "paper_btc": 0.012}
        with patch.object(config, "DRY_RUN", True):
            self.assertEqual(bot.balances(), {"USD": 321.0, "BTC": 0.012})

    def test_invalid_dry_run_value_fails_closed(self):
        with patch.dict("os.environ", {"DRY_RUN": "treu"}):
            with self.assertRaises(ValueError):
                config.env_bool("DRY_RUN", True)

    def test_explicit_false_parses_as_false(self):
        with patch.dict("os.environ", {"DRY_RUN": "false"}):
            self.assertIs(config.env_bool("DRY_RUN", True), False)


if __name__ == "__main__":
    unittest.main()
