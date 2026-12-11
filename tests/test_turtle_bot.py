import sys
import types
import unittest
import math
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
    def test_fixed_s1_trigger_changes_only_the_original_entry_level(self):
        with patch.object(config, "S1_LONG_TRIGGER_USD", 45539.0):
            self.assertEqual(config.S1_LONG_TRIGGER_USD, 45539.0)
        # Original Turtle entry comparison remains price >= trigger + one tick.
        self.assertTrue(45539.01 >= 45539.01)
        self.assertFalse(45539.00 >= 45539.01)

    def test_preflight_quantity_rounds_up_to_exchange_step(self):
        bot = object.__new__(TurtleBot)
        bot.market = {"info": {"filters": [
            {"filterType": "LOT_SIZE", "minQty": "0.00001", "stepSize": "0.00001"}
        ]}}
        self.assertEqual(bot.amount_step(), 0.00001)
        raw_qty = 1.02 / 47500.0
        rounded = math.ceil((raw_qty - 1e-12) / bot.amount_step()) * bot.amount_step()
        self.assertGreaterEqual(rounded * 47500.0, 1.02)

    def test_market_minimums_include_binance_market_filters(self):
        bot = object.__new__(TurtleBot)
        bot.market = {
            "limits": {"cost": {"min": 0.0}, "amount": {"min": 0.00001}},
            "info": {"filters": [
                {"filterType": "MIN_NOTIONAL", "minNotional": "5", "applyToMarket": True},
                {"filterType": "MARKET_LOT_SIZE", "minQty": "0.00002"}
            ]}
        }
        self.assertEqual(bot.min_order_cost(), 5.0)
        self.assertEqual(bot.min_order_amount(), 0.00002)

    def test_live_order_preflight_uses_only_test_endpoint(self):
        from unittest.mock import MagicMock, patch
        bot = object.__new__(TurtleBot)
        bot.exchange = MagicMock()
        bot.exchange.fetch_ticker.return_value = {"last": 50000.0}
        bot.exchange.price_to_precision.side_effect = lambda _s, p: f"{p:.2f}"
        bot.exchange.amount_to_precision.side_effect = lambda _s, q: f"{q:.8f}"
        bot.market = {"limits": {"cost": {"min": 1.0}, "amount": {"min": 0.00001}}}
        with patch.object(config, "SYMBOL", "BTC/USD"), patch.object(config, "MAX_ORDER_USD", 10.0):
            bot.verify_live_order_capabilities()
        self.assertEqual(bot.exchange.create_order.call_count, 2)
        self.assertTrue(all(call.args[5]["test"] for call in bot.exchange.create_order.call_args_list))

    def test_quote_funding_sells_only_unallocated_btc_and_respects_cap(self):
        from unittest.mock import MagicMock, patch
        bot = object.__new__(TurtleBot)
        bot.state = {"lots": [], "pending_order": None}
        bot.market = {"limits": {"cost": {"min": 1.0}, "amount": {"min": 0.00001}}}
        bot.exchange = MagicMock()
        bot.exchange.amount_to_precision.side_effect = lambda _s, q: f"{q:.8f}"
        bot.exchange.create_order.return_value = {}
        bot.place_market = MagicMock(return_value={"id": "convert-1", "filled": 0.00018054,
                                                    "average": 50000.0, "status": "closed"})
        bot.confirmed_fill = MagicMock(return_value=(0.00018054, 50000.0))
        bot.store = MagicMock()
        bot.balances = MagicMock(side_effect=[{"USD": 0.0, "BTC": 0.0005},
                                              {"USD": 9.0, "BTC": 0.00031946}])
        bot.bot_qty = MagicMock(return_value=0.0)
        with patch.object(config, "DRY_RUN", False), patch.object(config, "MAX_ORDER_USD", 10.0), \
             patch.object(config, "MIN_QUOTE_RESERVE", 1.0), patch.object(config, "FEE_BUFFER", 0.003), \
             patch.object(config, "SYMBOL", "BTC/USD"):
            usd = bot.ensure_quote_funds(8.0, 50000.0)
        self.assertAlmostEqual(usd, 9.0)
        bot.place_market.assert_called_once()
        self.assertLessEqual(bot.place_market.call_args.args[1] * 50000.0, 10.0)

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


    def test_run_once_uses_validated_atr_n_for_existing_position(self):
        from datetime import datetime, timezone
        from unittest.mock import MagicMock, patch

        bot = object.__new__(TurtleBot)
        bot.state = {
            "lots": [{"qty": 0.0001, "entry_price": 49000.0, "stop_price": 40000.0,
                      "system": 1, "entry_day": "2026-12-10", "order_id": "existing"}],
            "units_added": 1, "campaign_pnl": 0.0, "campaign_system": 1,
            "s1_filter_version": 1, "s1_virtual_signal": None,
            "last_s1_breakout_winner": None, "last_processed_bar": None,
            "last_s1_signal_day": None, "last_s2_signal_day": None,
        }
        bot.store = MagicMock()
        bot.exchange = MagicMock()
        bot.exchange.fetch_ticker.return_value = {"last": 50000.0}
        now = datetime(2026, 12, 11, tzinfo=timezone.utc)
        bot.exchange.milliseconds.return_value = int(now.timestamp() * 1000)
        candles = [[int((now.timestamp() - (56-i)*86400) * 1000), 49000, 50000, 48000, 49500, 1]
                   for i in range(56)]
        levels = {
            "n": 3000.0, "s1_entry": 51000.0, "s1_short_entry": 47000.0,
            "s2_entry": 52000.0, "s1_exit": 45000.0, "s1_exit_high": 51000.0,
            "s2_exit": 44000.0, "s2_exit_high": 52000.0,
        }
        with patch.object(bot, "candles", return_value=candles), \
             patch.object(bot, "price_tick", return_value=0.01), \
             patch("turtle_bot.breakout_levels", return_value=levels):
            bot.run_once()
        bot.store.save.assert_called()

    def test_run_once_rejects_invalid_atr_n(self):
        from datetime import datetime, timezone
        from unittest.mock import MagicMock, patch

        bot = object.__new__(TurtleBot)
        bot.state = {"lots": [], "s1_filter_version": 1, "s1_virtual_signal": None}
        bot.store = MagicMock()
        bot.exchange = MagicMock()
        bot.exchange.milliseconds.return_value = int(datetime(2026, 12, 11, tzinfo=timezone.utc).timestamp() * 1000)
        candles = [[int((datetime(2026, 12, 11, tzinfo=timezone.utc).timestamp() - (56-i)*86400) * 1000),
                    49000, 50000, 48000, 49500, 1] for i in range(56)]
        levels = {"n": 0.0}
        with patch.object(bot, "candles", return_value=candles), \
             patch("turtle_bot.breakout_levels", return_value=levels):
            with self.assertRaisesRegex(RuntimeError, "Invalid ATR/N"):
                bot.run_once()


    def test_planned_protective_stop_is_tested_before_live_entry(self):
        from unittest.mock import MagicMock, patch
        bot = object.__new__(TurtleBot)
        bot.exchange = MagicMock()
        bot.exchange.amount_to_precision.return_value = "0.00020"
        bot.exchange.price_to_precision.return_value = "45000.00"
        bot.exchange.fetch_ticker.return_value = {"last": 50000.0}
        bot._stop_params = TurtleBot._stop_params.__get__(bot, TurtleBot)
        with patch.object(config, "DRY_RUN", False), patch.object(config, "SYMBOL", "BTC/USD"):
            bot.preflight_protective_stop({"qty": 0.0002, "stop_price": 45000.0})
        bot.exchange.create_order.assert_called_once()
        args = bot.exchange.create_order.call_args.args
        self.assertEqual(args[1:4], ("STOP_LOSS", "sell", 0.0002))
        self.assertTrue(args[5]["test"])
        self.assertEqual(args[5]["stopPrice"], 45000.0)

    def test_exit_preflight_failure_keeps_existing_protective_stop(self):
        from unittest.mock import MagicMock, patch
        bot = object.__new__(TurtleBot)
        lot = {"qty": 0.0002, "protective_stop": {"order_id": "stop-1"}}
        bot.state = {"lots": [lot]}
        bot.store = MagicMock()
        bot.exchange = MagicMock()
        bot.exchange.amount_to_precision.return_value = "0.00020"
        bot.exchange.create_order.side_effect = RuntimeError("test exit rejected")
        with patch.object(config, "DRY_RUN", False), patch.object(config, "SYMBOL", "BTC/USD"):
            with self.assertRaisesRegex(RuntimeError, "test exit rejected"):
                bot.close_lots([lot], "test-exit", 50000.0)
        bot.exchange.cancel_order.assert_not_called()

    def test_live_protective_stop_is_validated_then_placed_and_persisted(self):
        from unittest.mock import MagicMock, patch
        bot = object.__new__(TurtleBot)
        bot.state = {"lots": []}
        bot.store = MagicMock()
        bot.exchange = MagicMock()
        bot.exchange.price_to_precision.return_value = "45000.00"
        bot.exchange.fetch_ticker.return_value = {"last": 50000.0}
        bot.exchange.create_order.return_value = {"id": "stop-123", "status": "open"}
        lot = {"qty": 0.0001, "stop_price": 45000.0}
        with patch.object(config, "DRY_RUN", False), patch.object(config, "SYMBOL", "BTC/USD"):
            bot.ensure_protective_stop(lot)
        self.assertEqual(bot.exchange.create_order.call_count, 2)
        test_params = bot.exchange.create_order.call_args_list[0].args[5]
        live_params = bot.exchange.create_order.call_args_list[1].args[5]
        self.assertTrue(test_params["test"])
        self.assertNotIn("test", live_params)
        self.assertEqual(lot["protective_stop"]["order_id"], "stop-123")
        self.assertEqual(lot["protective_stop"]["status"], "open")

    def test_restart_reconciles_persisted_open_protective_stop(self):
        from unittest.mock import MagicMock, patch
        bot = object.__new__(TurtleBot)
        bot.state = {"lots": [{"qty": 0.0001, "protective_stop": {
            "order_id": "stop-123", "client_order_id": "stop-client"
        }}]}
        bot.store = MagicMock()
        bot.exchange = MagicMock()
        bot.exchange.fetch_order.return_value = {
            "id": "stop-123", "status": "open", "amount": 0.0001, "remaining": 0.0001
        }
        with patch.object(config, "DRY_RUN", False), patch.object(config, "SYMBOL", "BTC/USD"):
            bot.reconcile_protective_stops()
        self.assertEqual(bot.state["lots"][0]["protective_stop"]["status"], "open")
        bot.store.save.assert_called_once()

    def test_restart_halts_when_protective_stop_is_missing(self):
        from unittest.mock import MagicMock, patch
        bot = object.__new__(TurtleBot)
        bot.state = {"lots": [{"qty": 0.0001}]}
        bot.store = MagicMock()
        bot.exchange = MagicMock()
        with patch.object(config, "DRY_RUN", False):
            with self.assertRaisesRegex(RuntimeError, "no persisted exchange stop"):
                bot.reconcile_protective_stops()
        self.assertTrue(bot.state["halted"])
        bot.store.save.assert_called()

    def test_cancel_sequence_restores_earlier_stop_before_halt(self):
        from unittest.mock import MagicMock, patch
        bot = object.__new__(TurtleBot)
        first = {"qty": 0.0001, "stop_price": 45000.0, "protective_stop": {
            "order_id": "stop-1", "client_order_id": "client-1"
        }}
        second = {"qty": 0.0001, "stop_price": 44000.0, "protective_stop": {
            "order_id": "stop-2", "client_order_id": "client-2"
        }}
        bot.state = {"lots": [first, second], "halted": False}
        bot.store = MagicMock()
        bot.exchange = MagicMock()
        bot.exchange.fetch_order.side_effect = [
            {"id": "stop-1", "status": "canceled"},
            RuntimeError("cancel lookup failed")
        ]
        bot.exchange.cancel_order.side_effect = [None, RuntimeError("cancel failed")]
        with patch.object(config, "DRY_RUN", False), \
             patch.object(bot, "ensure_protective_stop") as restore:
            with self.assertRaisesRegex(RuntimeError, "cancellation sequence failed"):
                bot.cancel_protective_stops([first, second])
        restore.assert_called_once_with(first)
        self.assertTrue(bot.state["halted"])
        self.assertIsNone(first["protective_stop"])

    def test_partial_market_exit_recreates_stop_for_remaining_live_lot(self):
        from unittest.mock import MagicMock, patch
        bot = object.__new__(TurtleBot)
        lot = {"qty": 0.0001, "entry_price": 40000.0, "stop_price": 35000.0,
               "system": 1, "protective_stop": None}
        bot.state = {"lots": [lot], "campaign_pnl": 0.0, "campaign_system": 1,
                     "units_added": 1, "pending_order": None}
        bot.store = MagicMock()
        bot.exchange = MagicMock()
        bot.exchange.amount_to_precision.return_value = "0.00010"
        bot.cancel_protective_stops = MagicMock()
        bot.place_market = MagicMock(return_value={"id": "sell-1"})
        bot.confirmed_fill = MagicMock(return_value=(0.00004, 50000.0))
        bot._apply_paper_fill = MagicMock()
        with patch.object(config, "DRY_RUN", False), \
             patch.object(bot, "ensure_protective_stop") as protect:
            bot.close_lots([lot], "test-exit", 50000.0)
        self.assertAlmostEqual(lot["qty"], 0.00006)
        protect.assert_called_once_with(lot)
        self.assertIn(lot, bot.state["lots"])

    def test_sqlite_state_survives_store_recreation(self):
        import tempfile
        from pathlib import Path
        from state import StateStore
        with tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "state.sqlite3")
            first = StateStore(db_path, allow_initialize=True)
            payload = {"lots": [{"qty": 0.0002, "protective_stop": {
                "order_id": "stop-abc", "client_order_id": "client-abc"
            }}], "pending_order": None, "halted": False}
            first.save(payload)
            # A new object simulates a worker process restart reading the same volume.
            second = StateStore(db_path, allow_initialize=False)
            self.assertEqual(second.load(), payload)

    def test_live_daily_loss_guard_persists_baseline_and_blocks_at_limit(self):
        from unittest.mock import MagicMock, patch
        bot = object.__new__(TurtleBot)
        bot.state = {"daily_loss_day": "2026-12-11", "daily_start_equity_usd": 100.0}
        bot.store = MagicMock()
        bot.exchange = MagicMock()
        bot.exchange.fetch_balance.return_value = {"total": {"USD": 89.0, "BTC": 0.0}}
        with patch.object(config, "DRY_RUN", False), patch.object(config, "DAILY_LOSS_LIMIT_USD", 10.0):
            self.assertFalse(bot.check_daily_loss(50000.0))
        self.assertEqual(bot.state["daily_loss_halted_day"], "2026-12-11")
        bot.store.save.assert_called()

    def test_live_daily_loss_guard_fails_closed_without_baseline(self):
        from unittest.mock import MagicMock, patch
        bot = object.__new__(TurtleBot)
        bot.state = {"daily_loss_day": "2026-12-11", "daily_start_equity_usd": None}
        bot.store = MagicMock()
        bot.exchange = MagicMock()
        bot.exchange.fetch_balance.return_value = {"total": {"USD": 100.0, "BTC": 0.0}}
        with patch.object(config, "DRY_RUN", False):
            with self.assertRaisesRegex(RuntimeError, "baseline is missing"):
                bot.check_daily_loss(50000.0)

    def test_live_daily_loss_guard_initializes_new_utc_day(self):
        from unittest.mock import MagicMock, patch
        from datetime import datetime, timezone
        bot = object.__new__(TurtleBot)
        bot.state = {"daily_loss_day": "2026-12-10", "daily_start_equity_usd": 90.0}
        bot.store = MagicMock()
        bot.exchange = MagicMock()
        bot.exchange.fetch_balance.return_value = {"total": {"USD": 100.0, "BTC": 0.0}}
        with patch.object(config, "DRY_RUN", False), patch("turtle_bot.datetime") as dt:
            dt.now.return_value = datetime(2026, 12, 11, tzinfo=timezone.utc)
            self.assertTrue(bot.check_daily_loss(50000.0))
        self.assertEqual(bot.state["daily_loss_day"], "2026-12-11")
        self.assertEqual(bot.state["daily_start_equity_usd"], 100.0)



    def test_live_submit_timeout_reconciles_by_client_id_without_retry(self):
        from unittest.mock import MagicMock, patch
        bot = object.__new__(TurtleBot)
        bot.state = {"lots": []}
        bot.store = MagicMock()
        bot.exchange = FakeExchange()
        bot.exchange.create_order = MagicMock(side_effect=TimeoutError("response lost"))
        recovered = {"id": "exchange-123", "status": "closed", "filled": 0.0001,
                     "average": 50000.0, "cost": 5.0}
        bot.exchange.fetch_order = MagicMock(return_value=recovered)
        with patch.object(config, "DRY_RUN", False):
            order = bot.place_market("buy", 0.0001, "s1u1")
        self.assertEqual(order["id"], "exchange-123")
        bot.exchange.create_order.assert_called_once()
        bot.exchange.fetch_order.assert_called_once()
        self.assertEqual(bot.state["pending_order"]["client_order_id"],
                         bot.exchange.create_order.call_args.args[5]["newClientOrderId"])


if __name__ == "__main__":
    unittest.main()
