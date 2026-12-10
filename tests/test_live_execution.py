import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import live_execution


class FakeExchange:
    def __init__(self, free_usd=25.0, free_btc=0.0, total_usd=None, total_btc=None):
        self.free_usd = free_usd
        self.free_btc = free_btc
        self.total_usd = free_usd if total_usd is None else total_usd
        self.total_btc = free_btc if total_btc is None else total_btc
        self.requests = []
        self.orders = []
        self.price = 50000.0

    def fetch_balance(self):
        return {
            "free": {"USD": self.free_usd, "BTC": self.free_btc},
            "total": {"USD": self.total_usd, "BTC": self.total_btc},
        }

    def fetch_ticker(self, symbol):
        return {"last": self.price}

    def market(self, symbol):
        return {
            "id": "BTCUSD",
            "limits": {"cost": {"min": 1.0}, "amount": {"min": 0.00001}},
        }

    def price_to_precision(self, symbol, price):
        return f"{float(price):.2f}"

    def amount_to_precision(self, symbol, amount):
        return f"{int(float(amount) * 100000000) / 100000000:.8f}"

    def request(self, *args):
        self.requests.append(args)
        return {}

    def create_order(self, symbol, order_type, side, amount):
        self.orders.append((symbol, order_type, side, amount))
        return {"id": "test-order-1"}

    def fetch_order(self, order_id, symbol):
        if self.orders:
            _, _, side, amount = self.orders[-1]
            amount = float(amount)
        else:
            # Used by the migration test to reconcile a previously completed order.
            side, amount = "sell", 0.0001
        return {
            "id": order_id,
            "status": "closed",
            "filled": amount,
            "cost": amount * self.price,
            "average": self.price,
            "fees": [{"cost": 0.05, "currency": "USD"}],
        }


class LiveExecutionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.state_path = Path(self.temp.name) / "live_state.json"
        self.env = patch.dict(os.environ, {
            "LIVE_TRADING": "true",
            "MAX_POSITION_USD": "10",
            "MAX_TOTAL_EXPOSURE_USD": "25",
            "DAILY_LOSS_LIMIT_USD": "10",
            "LIVE_STATE_PATH": str(self.state_path),
        })
        self.env.start()
        self.addCleanup(self.env.stop)
        self.addCleanup(self.temp.cleanup)
        live_execution.STATE = self.state_path

    def write_state(self, data):
        self.state_path.write_text(json.dumps(data))

    def read_state(self):
        return json.loads(self.state_path.read_text())

    def test_configured_order_cap_never_exceeds_hard_cap(self):
        with patch.dict(os.environ, {"MAX_POSITION_USD": "500"}):
            self.assertEqual(live_execution._configured_cap("MAX_POSITION_USD", 5.0), 5.0)

    def test_permission_test_uses_non_executing_buy_from_usd(self):
        exchange = FakeExchange(free_usd=25.0, free_btc=0.0)
        self.assertTrue(live_execution.validate_trade_permission(exchange))
        self.assertEqual(len(exchange.requests), 1)
        params = exchange.requests[0][3]
        self.assertEqual(params["side"], "BUY")
        self.assertEqual(params["symbol"], "BTCUSD")
        self.assertEqual(exchange.orders, [])

    def test_sell_is_blocked_without_bot_owned_inventory(self):
        self.write_state({"day": "", "day_start_equity": None, "positions": {}, "pending_order": None})
        exchange = FakeExchange(free_usd=25.0, free_btc=0.0005, total_usd=25.0, total_btc=0.0005)
        live_execution.process_signal(exchange, "BTC/USD", "SELL", 50000.0)
        self.assertEqual(exchange.orders, [])
        self.assertIsNone(self.read_state()["pending_order"])

    def test_sell_is_limited_to_recorded_bot_inventory(self):
        today = datetime.now(timezone.utc).date().isoformat()
        self.write_state({
            "day": today,
            "day_start_equity": 30.0,
            "positions": {"BTC/USD": {"qty": 0.0002, "cost": 9.0, "entry_fee_usd": 0.09, "entry_fee_known": True, "entry_price": 50000.0}},
            "pending_order": None,
        })
        exchange = FakeExchange(free_usd=25.0, free_btc=0.0005, total_usd=25.0, total_btc=0.0005)
        exchange.price = 52000.0
        live_execution.process_signal(exchange, "BTC/USD", "SELL", 52000.0)
        self.assertEqual(len(exchange.orders), 1)
        self.assertLessEqual(exchange.orders[0][3] * exchange.price, 5.0 + 1e-8)
        self.assertGreaterEqual(exchange.orders[0][3] * exchange.price, 4.99)
        self.assertIn("BTC/USD", self.read_state()["positions"])

    def test_buy_reactivating_dust_resets_stale_atr_high_water_mark(self):
        today = datetime.now(timezone.utc).date().isoformat()
        old_time = (datetime.now(timezone.utc) - __import__("datetime").timedelta(seconds=90)).isoformat()
        self.write_state({
            "day": today, "day_start_equity": 20.48902,
            "positions": {"BTC/USD": {
                "qty": 0.00000998, "cost": 0.50, "entry_fee_usd": 0.005,
                "entry_fee_known": True, "entry_price": 51000.0,
                "peak_price": 52000.0, "stop_price": 51800.0,
                "last_atr": 100.0, "last_buy_at": old_time,
                "dust_only": True, "dust_topup_not_viable": True,
                "dust_topup_attempted": True,
                "dust_topup_attempted_at": old_time,
                "dust_topup_order_id": "prior-lifecycle-topup",
            }},
            "pending_order": None,
        })
        exchange = FakeExchange(free_usd=20.0, free_btc=0.00000998,
                                total_usd=20.0, total_btc=0.00000998)
        exchange.price = 49000.0
        live_execution.process_signal(exchange, "BTC/USD", "BUY", 49000.0, atr=100.0)
        position = self.read_state()["positions"]["BTC/USD"]
        self.assertEqual(len(exchange.orders), 1)
        self.assertEqual(exchange.orders[0][2], "buy")
        self.assertFalse(position["dust_only"])
        self.assertFalse(position["dust_topup_not_viable"])
        self.assertFalse(position["dust_topup_attempted"])
        self.assertNotIn("dust_topup_attempted_at", position)
        self.assertNotIn("dust_topup_order_id", position)
        self.assertAlmostEqual(position["peak_price"], 49000.0, places=2)
        self.assertAlmostEqual(position["stop_price"], 48800.0, places=2)

        # A normal scan just below the new fill must not inherit the prior
        # trade's stop at 51,800 and immediately liquidate this re-entry.
        exchange.price = 48900.0
        live_execution.process_signal(exchange, "BTC/USD", "WAIT", 48900.0, atr=100.0)
        self.assertEqual(len(exchange.orders), 1)
        self.assertEqual(self.read_state()["positions"]["BTC/USD"]["qty"], position["qty"])

    def test_buy_consolidates_bot_owned_dust_without_losing_cost_basis(self):
        today = datetime.now(timezone.utc).date().isoformat()
        self.write_state({"day": today, "day_start_equity": 5.5,
                          "positions": {"BTC/USD": {"qty": 0.00000998, "cost": 0.50,
                          "entry_fee_usd": 0.01, "entry_fee_known": True,
                          "entry_price": 50000.0}},
                          "pending_order": None})
        exchange = FakeExchange(free_usd=5.0, free_btc=0.00000998, total_usd=5.0, total_btc=0.00000998)
        exchange.price = 49000.0
        live_execution.process_signal(exchange, "BTC/USD", "BUY", 49000.0)
        position = self.read_state()["positions"]["BTC/USD"]
        self.assertEqual(len(exchange.orders), 1)
        self.assertAlmostEqual(position["qty"], 0.00011202, places=8)
        self.assertAlmostEqual(position["cost"], 5.49996, places=5)
        self.assertAlmostEqual(position["entry_fee_usd"], 0.06, places=6)
        self.assertTrue(position["entry_fee_known"])

    def test_buy_allows_controlled_scale_in_after_one_minute(self):
        today = datetime.now(timezone.utc).date().isoformat()
        old_time = (datetime.now(timezone.utc) - __import__("datetime").timedelta(seconds=90)).isoformat()
        self.write_state({
            "day": today, "day_start_equity": 25.0,
            "positions": {"BTC/USD": {
                "qty": 0.0001, "cost": 5.0, "entry_fee_usd": 0.05,
                "entry_fee_known": True, "entry_price": 50000.0,
                "peak_price": 50000.0, "last_buy_at": old_time,
                "dust_topup_attempted": True
            }},
            "pending_order": None
        })
        exchange = FakeExchange(free_usd=20.0, free_btc=0.0001, total_usd=20.0, total_btc=0.0001)
        exchange.price = 49000.0
        live_execution.process_signal(exchange, "BTC/USD", "BUY", 49000.0)
        self.assertEqual(len(exchange.orders), 1)
        position = self.read_state()["positions"]["BTC/USD"]
        self.assertAlmostEqual(position["qty"], 0.00020204, places=7)
        self.assertAlmostEqual(position["cost"], 9.99996, places=5)
        self.assertTrue(position["dust_topup_attempted"])
        self.assertLess(position["entry_price"], 50000.0)
        self.assertEqual(len(position["lots"]), 2)
        self.assertTrue(position["last_buy_at"])


    def test_buy_signal_is_not_replaced_by_take_profit_sell_monitor(self):
        today = datetime.now(timezone.utc).date().isoformat()
        old_time = (datetime.now(timezone.utc) - __import__("datetime").timedelta(seconds=90)).isoformat()
        self.write_state({
            "day": today, "day_start_equity": 20.495,
            "positions": {"BTC/USD": {
                "qty": 0.0000099, "cost": 0.49, "entry_fee_usd": 0.005,
                "entry_fee_known": True, "entry_price": 49000.0,
                "last_buy_at": old_time
            }},
            "pending_order": None
        })
        exchange = FakeExchange(free_usd=20.0, free_btc=0.0000099,
                                total_usd=20.0, total_btc=0.0000099)
        exchange.price = 50000.0
        with self.assertLogs("cryptobot.live", level="INFO") as captured:
            live_execution.process_signal(exchange, "BTC/USD", "BUY", 50000.0)
        self.assertEqual(exchange.orders, [])
        self.assertTrue(any("refusing to average up" in line for line in captured.output))
        self.assertFalse(any("LIVE BLOCK SELL" in line for line in captured.output))

    def test_buy_refuses_to_average_up_above_position_entry(self):
        today = datetime.now(timezone.utc).date().isoformat()
        old_time = (datetime.now(timezone.utc) - __import__("datetime").timedelta(seconds=90)).isoformat()
        self.write_state({
            "day": today, "day_start_equity": 25.0,
            "positions": {"BTC/USD": {
                "qty": 0.0001, "cost": 5.0, "entry_fee_usd": 0.05,
                "entry_fee_known": True, "entry_price": 50000.0,
                "last_buy_at": old_time
            }},
            "pending_order": None
        })
        exchange = FakeExchange(free_usd=20.0, free_btc=0.0001, total_usd=20.0, total_btc=0.0001)
        exchange.price = 50001.0
        live_execution.process_signal(exchange, "BTC/USD", "BUY", 50001.0)
        self.assertEqual(exchange.orders, [])
        self.assertAlmostEqual(self.read_state()["positions"]["BTC/USD"]["qty"], 0.0001, places=8)

    def test_buy_scale_in_cooldown_blocks_repeated_buy(self):
        today = datetime.now(timezone.utc).date().isoformat()
        self.write_state({
            "day": today, "day_start_equity": 25.0,
            "positions": {"BTC/USD": {
                "qty": 0.0001, "cost": 5.0, "entry_fee_usd": 0.05,
                "entry_fee_known": True, "entry_price": 50000.0,
                "last_buy_at": datetime.now(timezone.utc).isoformat()
            }},
            "pending_order": None
        })
        exchange = FakeExchange(free_usd=20.0, free_btc=0.0001, total_usd=20.0, total_btc=0.0001)
        live_execution.process_signal(exchange, "BTC/USD", "BUY", 50000.0)
        self.assertEqual(exchange.orders, [])

    def test_buy_respects_five_dollar_order_cap(self):
        self.write_state({"day": "", "day_start_equity": None, "positions": {}, "pending_order": None})
        exchange = FakeExchange(free_usd=100.0, free_btc=0.0, total_usd=100.0, total_btc=0.0)
        live_execution.process_signal(exchange, "BTC/USD", "BUY", 50000.0)
        self.assertEqual(len(exchange.orders), 1)
        self.assertLessEqual(exchange.orders[0][3] * 50000.0, 5.0 + 1e-8)
        self.assertGreaterEqual(exchange.orders[0][3] * 50000.0, 4.99)

    def test_existing_bootstrap_state_reconciles_fee_without_selling_again(self):
        self.write_state({"day": "", "day_start_equity": None, "positions": {},
                          "pending_order": None,
                          "bootstrap": {"complete": True, "order_id": "test-order-1",
                                        "proceeds_usd": 5.0}})
        exchange = FakeExchange(free_usd=5.0, free_btc=0.0, total_usd=5.0, total_btc=0.0)
        self.assertFalse(live_execution.ensure_bootstrap_funds(exchange))
        state = self.read_state()
        self.assertTrue(state["bootstrap"]["fee_known"])
        self.assertAlmostEqual(state["bootstrap"]["fee_usd"], 0.05)
        self.assertAlmostEqual(state["fees_paid_usd"], 0.05)
        self.assertEqual(exchange.orders, [])

    def test_authorized_btc_funding_converts_balance_in_five_dollar_chunks_and_only_once(self):
        with patch.dict(os.environ, {"BTC_FUNDING_LIMIT_USD": "25"}):
            exchange = FakeExchange(free_usd=0.04, free_btc=0.0005, total_usd=0.04, total_btc=0.0005)
            self.assertTrue(live_execution.ensure_authorized_btc_funding(exchange))
            self.assertEqual(len(exchange.orders), 5)
            self.assertTrue(all(order[2] == "sell" for order in exchange.orders))
            self.assertTrue(all(order[3] * exchange.price <= 5.0 + 1e-8 for order in exchange.orders))
            total_gross = sum(order[3] * exchange.price for order in exchange.orders)
            self.assertLessEqual(total_gross, 25.0 + 1e-8)
            funding = self.read_state()["btc_funding"]
            self.assertTrue(funding["complete"])
            self.assertAlmostEqual(funding["gross_sold_usd"], total_gross, places=6)
            self.assertFalse(live_execution.ensure_authorized_btc_funding(exchange))
            self.assertEqual(len(exchange.orders), 5)

    def test_completed_authorized_funding_reconciles_existing_bot_position(self):
        self.write_state({
            "day": "", "day_start_equity": None,
            "positions": {"BTC/USD": {
                "qty": 0.00009, "cost": 4.50, "entry_fee_usd": 0.045,
                "entry_fee_known": True, "entry_price": 50000.0
            }},
            "pending_order": None,
            "btc_funding": {
                "complete": True, "authorized_limit_usd": 25.0,
                "sold_btc": 0.00048, "gross_sold_usd": 23.8628,
                "fees_usd": 0.0048,
                "orders": [
                    {"order_id": "a", "filled_btc": 0.0001, "gross_proceeds_usd": 4.9721, "fee_usd": 0.001, "fee_known": True},
                    {"order_id": "b", "filled_btc": 0.0001, "gross_proceeds_usd": 4.9721, "fee_usd": 0.001, "fee_known": True},
                    {"order_id": "c", "filled_btc": 0.0001, "gross_proceeds_usd": 4.9721, "fee_usd": 0.001, "fee_known": True},
                    {"order_id": "d", "filled_btc": 0.0001, "gross_proceeds_usd": 4.9702, "fee_usd": 0.001, "fee_known": True},
                    {"order_id": "e", "filled_btc": 0.00008, "gross_proceeds_usd": 3.9763, "fee_usd": 0.0008, "fee_known": True},
                ],
                "position_reconciled": False
            }
        })
        with patch.dict(os.environ, {"BTC_FUNDING_LIMIT_USD": "25"}):
            exchange = FakeExchange(free_usd=23.8, free_btc=0.0000057, total_usd=23.8, total_btc=0.0000057)
            self.assertFalse(live_execution.ensure_authorized_btc_funding(exchange))
        state = self.read_state()
        self.assertNotIn("BTC/USD", state["positions"])
        self.assertTrue(state["btc_funding"]["position_reconciled"])
        self.assertEqual(len(exchange.orders), 0)
        self.assertAlmostEqual(state["realized_pnl_usd"], -0.0716, places=3)
        self.assertEqual(state["closed_trades"][-1]["source"], "user_authorized_btc_funding_reconciliation")

    def test_authorized_btc_funding_is_disabled_without_explicit_limit(self):
        with patch.dict(os.environ, {"BTC_FUNDING_LIMIT_USD": "0"}):
            exchange = FakeExchange(free_usd=0.04, free_btc=0.0005)
            self.assertFalse(live_execution.ensure_authorized_btc_funding(exchange))
            self.assertEqual(exchange.orders, [])
            self.assertFalse(self.state_path.exists())

    def test_bootstrap_sells_at_most_five_dollars_once(self):
        exchange = FakeExchange(free_usd=0.0, free_btc=0.0002, total_usd=0.0, total_btc=0.0002)
        self.assertTrue(live_execution.ensure_bootstrap_funds(exchange))
        self.assertEqual(len(exchange.orders), 1)
        symbol, order_type, side, amount = exchange.orders[0]
        self.assertEqual((symbol, order_type, side), ("BTC/USD", "market", "sell"))
        self.assertLessEqual(amount * 50000.0, 5.0 + 1e-8)
        self.assertTrue(self.read_state()["bootstrap"]["complete"])
        self.assertFalse(live_execution.ensure_bootstrap_funds(exchange))
        self.assertEqual(len(exchange.orders), 1)

    def test_manual_btc_is_not_counted_as_bot_exposure_or_sold(self):
        self.write_state({"day": "", "day_start_equity": None, "positions": {}, "pending_order": None})
        exchange = FakeExchange(free_usd=25.0, free_btc=0.01, total_usd=25.0, total_btc=0.01)
        live_execution.process_signal(exchange, "BTC/USD", "BUY", 50000.0)
        self.assertEqual(len(exchange.orders), 1)
        self.assertEqual(exchange.orders[0][2], "buy")
        self.assertLessEqual(exchange.orders[0][3] * 50000.0, 5.0 + 1e-8)
        self.assertGreaterEqual(exchange.orders[0][3] * 50000.0, 4.99)

    def test_fifo_lot_allocation_uses_each_buy_cost_and_fee(self):
        position = {
            "qty": 0.0002, "cost": 9.0, "entry_fee_usd": 0.09,
            "entry_fee_known": True, "entry_price": 45000.0,
            "lots": [
                {"lot_id": "buy-1", "buy_order_id": "buy-1", "qty": 0.0001,
                 "cost_usd": 4.0, "entry_fee_usd": 0.04, "fee_known": True},
                {"lot_id": "buy-2", "buy_order_id": "buy-2", "qty": 0.0001,
                 "cost_usd": 5.0, "entry_fee_usd": 0.05, "fee_known": True},
            ],
        }
        result = live_execution._fifo_cost_allocation(position, 0.00015, mutate=True)
        self.assertAlmostEqual(result["entry_cost_usd"], 6.5, places=8)
        self.assertAlmostEqual(result["entry_fee_usd"], 0.065, places=8)
        self.assertTrue(result["entry_fee_known"])
        self.assertEqual([x["buy_order_id"] for x in result["allocations"]], ["buy-1", "buy-2"])
        self.assertAlmostEqual(result["allocations"][0]["qty_disposed"], 0.0001, places=10)
        self.assertAlmostEqual(result["allocations"][1]["qty_disposed"], 0.00005, places=10)
        self.assertAlmostEqual(position["qty"], 0.00005, places=10)
        self.assertAlmostEqual(position["cost"], 2.5, places=8)
        self.assertAlmostEqual(position["entry_fee_usd"], 0.025, places=8)
        self.assertEqual(len(position["lots"]), 1)
        self.assertEqual(position["lots"][0]["buy_order_id"], "buy-2")

    def test_fifo_sale_reports_net_profit_for_each_lot_after_both_fees(self):
        fifo_result = {
            "entry_fee_known": True,
            "allocations": [
                {"lot_id": "buy-1", "buy_order_id": "buy-1", "qty_disposed": 0.0001,
                 "entry_cost_usd": 4.0, "entry_fee_usd": 0.04, "fee_known": True},
                {"lot_id": "buy-2", "buy_order_id": "buy-2", "qty_disposed": 0.00005,
                 "entry_cost_usd": 2.5, "entry_fee_usd": 0.025, "fee_known": True},
            ],
        }
        allocations, total = live_execution._allocate_sale_proceeds_to_lots(
            fifo_result, gross_proceeds_usd=6.8, sell_fee_usd=0.0068,
            sell_fee_known=True, sold_qty=0.00015, disposed_qty=0.00015,
        )
        self.assertAlmostEqual(sum(x["gross_proceeds_usd"] for x in allocations), 6.8, places=8)
        self.assertAlmostEqual(sum(x["sell_fee_usd"] for x in allocations), 0.0068, places=8)
        self.assertAlmostEqual(sum(x["net_profit_usd"] for x in allocations), total, places=8)
        self.assertAlmostEqual(total, 6.8 - 0.0068 - 6.5 - 0.065, places=8)
        self.assertGreater(allocations[0]["net_profit_usd"], 0)
        self.assertLess(allocations[1]["net_profit_usd"], 0)

    def test_btc_denominated_sell_fee_does_not_receive_sale_proceeds(self):
        fifo_result = {
            "entry_fee_known": True,
            "allocations": [
                {"lot_id": "buy-1", "qty_disposed": 0.0001,
                 "entry_cost_usd": 4.8, "entry_fee_usd": 0.0048, "fee_known": True},
                {"lot_id": "buy-2", "qty_disposed": 0.000001,
                 "entry_cost_usd": 0.05, "entry_fee_usd": 0.00005, "fee_known": True},
            ],
        }
        allocations, total = live_execution._allocate_sale_proceeds_to_lots(
            fifo_result, gross_proceeds_usd=4.8, sell_fee_usd=0.00485,
            sell_fee_known=True, sold_qty=0.0001, disposed_qty=0.000101,
        )
        self.assertAlmostEqual(allocations[0]["gross_proceeds_usd"], 4.8, places=8)
        self.assertAlmostEqual(allocations[1]["gross_proceeds_usd"], 0.0, places=8)
        self.assertAlmostEqual(sum(x["sell_fee_usd"] for x in allocations), 0.00485, places=8)
        self.assertAlmostEqual(total, 4.8 - 0.00485 - 4.85 - 0.00485, places=8)

    def test_legacy_aggregate_position_migrates_to_one_fifo_lot(self):
        position = {
            "qty": 0.0001, "cost": 4.75, "entry_fee_usd": 0.0048,
            "entry_fee_known": True, "entry_price": 47500.0, "order_id": "old-buy-7",
        }
        lots = live_execution._ensure_position_lots(position)
        self.assertEqual(len(lots), 1)
        self.assertEqual(lots[0]["buy_order_id"], "old-buy-7")
        self.assertAlmostEqual(lots[0]["cost_usd"], 4.75)
        self.assertAlmostEqual(lots[0]["entry_fee_usd"], 0.0048)
        self.assertTrue(lots[0]["fee_known"])

    def test_buy_stores_fee_and_sell_calculates_net_realized_profit(self):
        today = datetime.now(timezone.utc).date().isoformat()
        self.write_state({"day": today, "day_start_equity": 100.0,
                          "positions": {}, "pending_order": None})
        exchange = FakeExchange(free_usd=100.0, free_btc=0.0, total_usd=100.0, total_btc=0.0)
        live_execution.process_signal(exchange, "BTC/USD", "BUY", 50000.0)
        bought = self.read_state()["positions"]["BTC/USD"]
        self.assertAlmostEqual(bought["entry_fee_usd"], 0.05)
        self.assertTrue(bought["entry_fee_known"])
        self.assertEqual(len(bought["lots"]), 1)
        self.assertEqual(bought["lots"][0]["buy_order_id"], "test-order-1")
        exchange.free_btc = bought["qty"]
        exchange.total_btc = bought["qty"]
        exchange.free_usd = 90.0
        exchange.total_usd = 90.0
        live_execution.process_signal(exchange, "BTC/USD", "SELL", 50000.0)
        self.assertEqual(len(exchange.orders), 1)
        self.assertIn("BTC/USD", self.read_state()["positions"])
        exchange.price = 50500.0
        live_execution.process_signal(exchange, "BTC/USD", "SELL", 50500.0)
        self.assertEqual(len(exchange.orders), 1)  # Below 2% net-profit target.
        exchange.price = 53000.0
        # The take-profit must trigger even when the strategy signal is WAIT.
        live_execution.process_signal(exchange, "BTC/USD", "WAIT", 52000.0)
        closed = self.read_state()
        self.assertEqual(len(exchange.orders), 2)
        self.assertGreater(closed["realized_pnl_usd"], 0)
        self.assertGreater(closed["fees_paid_usd"], 0)
        self.assertGreater(closed["closed_trades"][-1]["net_profit_usd"], 0)
        self.assertTrue(closed["closed_trades"][-1]["fee_complete"])


    def test_precision_ceil_infers_decimal_places_when_ccxt_mode_is_unrecognized(self):
        exchange = FakeExchange()
        exchange.precisionMode = 0  # Adapter mode is nonstandard/unset.
        exchange.market = lambda symbol: {
            "precision": {"amount": 5},
        }
        exchange.amount_to_precision = lambda symbol, amount: f"{int(float(amount) * 100000) / 100000:.5f}"

        rounded = live_execution._amount_to_precision_ceil(
            exchange, "BTC/USD", 0.000021875, exchange.market("BTC/USD")
        )
        self.assertAlmostEqual(rounded, 0.00003, places=8)
        self.assertGreaterEqual(rounded * 48000.0, 1.0)

    def test_dust_topup_rounds_up_when_ccxt_would_truncate_below_minimum(self):
        today = datetime.now(timezone.utc).date().isoformat()
        self.write_state({
            "day": today,
            "day_start_equity": 23.95,
            "positions": {"BTC/USD": {
                "qty": 0.00000996, "cost": 0.48, "entry_fee_usd": 0.0048,
                "entry_fee_known": True, "entry_price": 48192.77
            }},
            "pending_order": None
        })
        exchange = FakeExchange(free_usd=23.45, free_btc=0.00000996,
                                total_usd=23.45, total_btc=0.00000996)
        exchange.price = 48000.0
        # Binance.US market metadata uses five decimal places for BTC amount;
        # CCXT's normal formatter truncates .000021875 to .00002 ($0.96).
        exchange.precisionMode = 2  # CCXT DECIMAL_PLACES
        exchange.market = lambda symbol: {
            "id": "BTCUSD",
            "limits": {"cost": {"min": 1.0}, "amount": {"min": 0.00001}},
            "precision": {"amount": 5},
        }
        exchange.amount_to_precision = lambda symbol, amount: f"{int(float(amount) * 100000) / 100000:.5f}"

        with patch.dict(os.environ, {"DUST_TOPUP_ENABLED": "true"}):
            live_execution.process_signal(exchange, "BTC/USD", "SELL", 48000.0)

        self.assertEqual(len(exchange.orders), 1)
        self.assertEqual(exchange.orders[0][2], "buy")
        topup_amount = exchange.orders[0][3]
        self.assertAlmostEqual(topup_amount, 0.00003, places=8)
        self.assertGreaterEqual(topup_amount * exchange.price, 1.0)
        self.assertLessEqual(topup_amount * exchange.price, 5.0)
        position = self.read_state()["positions"]["BTC/USD"]
        self.assertTrue(position["dust_topup_attempted"])
        self.assertGreaterEqual(position["qty"], 0.000039)

    def test_dust_topup_runs_when_sell_precision_raises_for_sub_step_balance(self):
        today = datetime.now(timezone.utc).date().isoformat()
        self.write_state({
            "day": today, "day_start_equity": 23.95,
            "positions": {"BTC/USD": {
                "qty": 0.00000996, "cost": 0.48, "entry_fee_usd": 0.0048,
                "entry_fee_known": True, "entry_price": 48192.77
            }},
            "pending_order": None
        })
        exchange = FakeExchange(free_usd=23.45, free_btc=0.00000996,
                                total_usd=23.45, total_btc=0.00000996)
        exchange.price = 48000.0
        exchange.precisionMode = 2
        exchange.market = lambda symbol: {
            "id": "BTCUSD",
            "limits": {"cost": {"min": 1.0}, "amount": {"min": 0.00001}},
            "precision": {"amount": 5},
        }
        def precision_raises_below_step(symbol, amount):
            if float(amount) < 0.00001:
                raise ValueError("InvalidOrder: amount below BTC step")
            return f"{int(float(amount) * 100000) / 100000:.5f}"
        exchange.amount_to_precision = precision_raises_below_step

        with patch.dict(os.environ, {"DUST_TOPUP_ENABLED": "true"}):
            live_execution.process_signal(exchange, "BTC/USD", "SELL", 48000.0)

        self.assertEqual(len(exchange.orders), 1)
        self.assertEqual(exchange.orders[0][2], "buy")
        self.assertAlmostEqual(exchange.orders[0][3], 0.00003, places=8)
        self.assertTrue(self.read_state()["positions"]["BTC/USD"]["dust_topup_attempted"])

    def test_dust_topup_runs_when_raw_btc_exceeds_amount_min_but_rounded_notional_does_not(self):
        today = datetime.now(timezone.utc).date().isoformat()
        self.write_state({
            "day": today, "day_start_equity": 24.0,
            "positions": {"BTC/USD": {
                "qty": 0.00002985, "cost": 1.42, "entry_fee_usd": 0.0142,
                "entry_fee_known": True, "entry_price": 47571.0,
                "peak_price": 48544.66, "stop_price": 48386.77, "last_atr": 72.0
            }},
            "pending_order": None
        })
        exchange = FakeExchange(free_usd=22.50, free_btc=0.00002985,
                                total_usd=22.50, total_btc=0.00002985)
        exchange.price = 47571.0
        exchange.precisionMode = 4  # CCXT TICK_SIZE, Binance.US LOT_SIZE
        exchange.market = lambda symbol: {
            "id": "BTCUSD",
            "limits": {"cost": {"min": 1.0}, "amount": {"min": 0.00001}},
            "precision": {"amount": 0.00001},
        }
        exchange.amount_to_precision = lambda symbol, amount: f"{int(float(amount) * 100000) / 100000:.5f}"

        with patch.dict(os.environ, {"DUST_TOPUP_ENABLED": "true"}):
            live_execution.process_signal(exchange, "BTC/USD", "SELL", 47571.0)

        self.assertEqual(len(exchange.orders), 1)
        self.assertEqual(exchange.orders[0][2], "buy")
        self.assertAlmostEqual(exchange.orders[0][3], 0.00003, places=8)
        position = self.read_state()["positions"]["BTC/USD"]
        self.assertTrue(position["dust_topup_attempted"])
        self.assertGreater(position["qty"] * exchange.price, 2.0)
        self.assertLessEqual(exchange.orders[0][3] * exchange.price, 5.0 + 1e-8)

    def test_authorized_dust_topup_is_once_per_position_and_respects_caps(self):
        today = datetime.now(timezone.utc).date().isoformat()
        self.write_state({
            "day": today,
            "day_start_equity": 23.95,
            "positions": {"BTC/USD": {
                "qty": 0.00000996, "cost": 0.48, "entry_fee_usd": 0.0048,
                "entry_fee_known": True, "entry_price": 48192.77,
                "peak_price": 48544.66, "stop_price": 48356.68, "last_atr": 108.0
            }},
            "pending_order": None
        })
        exchange = FakeExchange(free_usd=23.45, free_btc=0.00000996,
                                total_usd=23.45, total_btc=0.00000996)
        exchange.price = 48000.0
        with patch.dict(os.environ, {"DUST_TOPUP_ENABLED": "true"}):
            live_execution.process_signal(exchange, "BTC/USD", "SELL", 48000.0)
        self.assertEqual(len(exchange.orders), 1)
        self.assertEqual(exchange.orders[0][2], "buy")
        self.assertLessEqual(exchange.orders[0][3] * exchange.price, 5.0 + 1e-8)
        position = self.read_state()["positions"]["BTC/USD"]
        self.assertTrue(position["dust_topup_attempted"])
        self.assertGreater(position["qty"], 0.00001)
        self.assertGreater(position["cost"], 0.48)
        self.assertTrue(position["entry_fee_known"])

        # The exchange balance fixture remains below minimum. The persisted
        # guard must prevent a second purchase for this same position.
        live_execution.process_signal(exchange, "BTC/USD", "SELL", 48000.0)
        self.assertEqual(len(exchange.orders), 1)
        self.assertEqual(exchange.orders[0][2], "buy")

    def test_dust_topup_can_be_disabled(self):
        today = datetime.now(timezone.utc).date().isoformat()
        self.write_state({
            "day": today, "day_start_equity": 23.95,
            "positions": {"BTC/USD": {
                "qty": 0.00000996, "cost": 0.48, "entry_fee_usd": 0.0048,
                "entry_fee_known": True, "entry_price": 48192.77
            }},
            "pending_order": None
        })
        exchange = FakeExchange(free_usd=23.45, free_btc=0.00000996,
                                total_usd=23.45, total_btc=0.00000996)
        with patch.dict(os.environ, {"DUST_TOPUP_ENABLED": "false"}):
            live_execution.process_signal(exchange, "BTC/USD", "SELL", 48000.0)
        self.assertEqual(exchange.orders, [])
        self.assertFalse(self.read_state()["positions"]["BTC/USD"].get("dust_topup_attempted", False))

    def test_partial_sell_is_resized_to_preserve_tradable_btc_remainder(self):
        today = datetime.now(timezone.utc).date().isoformat()
        self.write_state({
            "day": today, "day_start_equity": 5.5,
            "positions": {"BTC/USD": {
                "qty": 0.00011, "cost": 5.50, "entry_fee_usd": 0.055,
                "entry_fee_known": True, "entry_price": 50000.0
            }},
            "pending_order": None
        })
        exchange = FakeExchange(free_usd=0.0, free_btc=0.0001005,
                                total_usd=0.0, total_btc=0.0001005)
        exchange.price = 53000.0
        live_execution.process_signal(exchange, "BTC/USD", "SELL", 53000.0)
        self.assertEqual(len(exchange.orders), 1)
        self.assertLessEqual(exchange.orders[0][3] * exchange.price, 5.0 + 1e-8)
        remaining = self.read_state()["positions"]["BTC/USD"]["qty"]
        self.assertGreaterEqual(remaining, 0.00001)
        self.assertGreaterEqual(remaining * exchange.price, 1.0)

    def test_partial_atr_exit_keeps_residual_above_rounded_exchange_minimum(self):
        today = datetime.now(timezone.utc).date().isoformat()
        self.write_state({
            "day": today, "day_start_equity": 25.0,
            "positions": {"BTC/USD": {
                "qty": 0.00011, "cost": 5.50, "entry_fee_usd": 0.055,
                "entry_fee_known": True, "entry_price": 50000.0,
                "peak_price": 50000.0, "stop_price": 48000.0, "last_atr": 100.0
            }},
            "pending_order": None
        })
        exchange = FakeExchange(free_usd=25.0, free_btc=0.00011,
                                total_usd=25.0, total_btc=0.00011)
        exchange.price = 47385.0
        exchange.precisionMode = 4  # CCXT TICK_SIZE
        exchange.market = lambda symbol: {
            "id": "BTCUSD",
            "limits": {"cost": {"min": 1.0}, "amount": {"min": 0.00001}},
            "precision": {"amount": 0.00001},
        }
        exchange.amount_to_precision = lambda symbol, amount: f"{int(float(amount) * 100000) / 100000:.5f}"

        live_execution.process_signal(exchange, "BTC/USD", "WAIT", 47385.0, atr=100.0)

        self.assertEqual(len(exchange.orders), 1)
        self.assertEqual(exchange.orders[0][2], "sell")
        self.assertAlmostEqual(exchange.orders[0][3], 0.00007, places=8)
        remaining = self.read_state()["positions"]["BTC/USD"]["qty"]
        rounded_remaining = float(exchange.amount_to_precision("BTC/USD", remaining))
        self.assertGreaterEqual(rounded_remaining, 0.00001)
        self.assertGreaterEqual(rounded_remaining * exchange.price, 1.0)

    def test_atr_exit_falls_back_when_safe_partial_is_below_precision_step(self):
        today = datetime.now(timezone.utc).date().isoformat()
        self.write_state({
            "day": today, "day_start_equity": 25.0,
            "positions": {"BTC/USD": {
                "qty": 0.000031, "cost": 1.55, "entry_fee_usd": 0.0155,
                "entry_fee_known": True, "entry_price": 50000.0,
                "peak_price": 50000.0, "stop_price": 48300.0, "last_atr": 100.0
            }},
            "pending_order": None
        })
        exchange = FakeExchange(free_usd=22.0, free_btc=0.000031,
                                total_usd=22.0, total_btc=0.000031)
        exchange.price = 47600.0
        exchange.precisionMode = 4
        exchange.market = lambda symbol: {
            "id": "BTCUSD",
            "limits": {"cost": {"min": 1.0}, "amount": {"min": 0.00001}},
            "precision": {"amount": 0.00001},
        }

        def precision_with_ccxt_minimum(symbol, amount):
            if amount < 0.00001:
                raise ValueError("InvalidOrder: amount below BTC step")
            return f"{int(float(amount) * 100000) / 100000:.5f}"

        exchange.amount_to_precision = precision_with_ccxt_minimum
        live_execution.process_signal(exchange, "BTC/USD", "WAIT", 47600.0, atr=100.0)

        self.assertEqual(len(exchange.orders), 1)
        self.assertEqual(exchange.orders[0][2], "sell")
        self.assertAlmostEqual(exchange.orders[0][3], 0.00003, places=8)
        remaining = self.read_state()["positions"]["BTC/USD"]
        self.assertGreater(remaining["qty"], 0)
        self.assertLess(remaining["qty"], 0.00001)
        self.assertTrue(remaining["dust_only"])
        self.assertTrue(remaining["dust_topup_not_viable"])

    def test_atr_exit_sells_valid_slice_when_precision_would_leave_dust(self):
        today = datetime.now(timezone.utc).date().isoformat()
        self.write_state({
            "day": today, "day_start_equity": 25.0,
            "positions": {"BTC/USD": {
                "qty": 0.0000399, "cost": 1.995, "entry_fee_usd": 0.02,
                "entry_fee_known": True, "entry_price": 50000.0,
                "peak_price": 50000.0, "stop_price": 48300.0, "last_atr": 100.0
            }},
            "pending_order": None
        })
        exchange = FakeExchange(free_usd=22.0, free_btc=0.00004565,
                                total_usd=22.0, total_btc=0.00004565)
        exchange.price = 47600.0
        exchange.precisionMode = 4  # CCXT TICK_SIZE, as returned by Binance.US
        exchange.market = lambda symbol: {
            "id": "BTCUSD",
            "limits": {"cost": {"min": 1.0}, "amount": {"min": 0.00001}},
            "precision": {"amount": 0.00001},
        }
        # Emulate Binance.US LOT_SIZE formatting: truncate, never round upward.
        exchange.amount_to_precision = lambda symbol, amount: f"{int(float(amount) * 100000) / 100000:.5f}"

        live_execution.process_signal(exchange, "BTC/USD", "WAIT", 47600.0, atr=100.0)

        self.assertEqual(len(exchange.orders), 1)
        self.assertEqual(exchange.orders[0][2], "sell")
        self.assertAlmostEqual(exchange.orders[0][3], 0.00003, places=8)
        self.assertLessEqual(exchange.orders[0][3] * exchange.price, 5.0 + 1e-8)
        state = self.read_state()
        remaining = state["positions"]["BTC/USD"]
        self.assertAlmostEqual(remaining["qty"], 0.0000099, places=8)
        self.assertTrue(remaining["dust_topup_not_viable"])
        self.assertTrue(remaining["dust_only"])
        self.assertEqual(remaining["dust_topup_not_viable_reason"], "precision_limited_residual")

        # Do not spend another $1+ on a top-up that cannot remove the
        # sub-step BTC fee remainder; it remains tracked as bot-owned dust.
        exchange.free_btc = remaining["qty"]
        exchange.total_btc = remaining["qty"]
        with patch.dict(os.environ, {"DUST_TOPUP_ENABLED": "true"}):
            live_execution.process_signal(exchange, "BTC/USD", "SELL", 47600.0)
        self.assertEqual(len(exchange.orders), 1)

    def test_dust_only_remainder_does_not_block_a_later_buy_signal(self):
        today = datetime.now(timezone.utc).date().isoformat()
        self.write_state({
            "day": today, "day_start_equity": 22.4851,
            "positions": {"BTC/USD": {
                "qty": 0.0000099, "cost": 0.49, "entry_fee_usd": 0.005,
                "entry_fee_known": True, "entry_price": 50000.0,
                "dust_only": True, "dust_topup_not_viable": True,
                "dust_topup_not_viable_reason": "precision_limited_residual"
            }},
            "pending_order": None
        })
        exchange = FakeExchange(free_usd=22.0, free_btc=0.0000099,
                                total_usd=22.0, total_btc=0.0000099)
        exchange.price = 49000.0
        live_execution.process_signal(exchange, "BTC/USD", "BUY", 49000.0)
        self.assertEqual(len(exchange.orders), 1)
        self.assertEqual(exchange.orders[0][2], "buy")
        position = self.read_state()["positions"]["BTC/USD"]
        self.assertFalse(position["dust_only"])
        self.assertFalse(position["dust_topup_not_viable"])

    def test_atr_stop_allows_protective_exit_below_break_even(self):
        self.write_state({"day": "", "day_start_equity": None, "positions": {}, "pending_order": None})
        exchange = FakeExchange(free_usd=100.0, free_btc=0.0, total_usd=100.0, total_btc=0.0)
        live_execution.process_signal(exchange, "BTC/USD", "BUY", 50000.0, atr=100.0)
        self.assertEqual(len(exchange.orders), 1)
        position = self.read_state()["positions"]["BTC/USD"]
        self.assertAlmostEqual(position["stop_price"], 49800.0, places=2)
        exchange.free_btc = position["qty"]
        exchange.total_btc = position["qty"]
        exchange.price = 49700.0
        live_execution.process_signal(exchange, "BTC/USD", "WAIT", 49700.0, atr=100.0)
        self.assertEqual(len(exchange.orders), 2)
        self.assertEqual(exchange.orders[-1][2], "sell")
        closed_state = self.read_state()
        self.assertNotIn("BTC/USD", closed_state["positions"])
        self.assertLess(closed_state["realized_pnl_usd"], 0)

    def test_daily_loss_limit_blocks_new_buys_at_two_percent(self):
        today = datetime.now(timezone.utc).date().isoformat()
        self.write_state({
            "day": today,
            "day_start_equity": 100.0,
            "positions": {},
            "pending_order": None,
        })
        exchange = FakeExchange(free_usd=97.9, free_btc=0.0, total_usd=97.9, total_btc=0.0)
        live_execution.process_signal(exchange, "BTC/USD", "BUY", 50000.0)
        self.assertEqual(exchange.orders, [])

    def test_daily_loss_below_two_percent_still_allows_valid_buy(self):
        today = datetime.now(timezone.utc).date().isoformat()
        self.write_state({
            "day": today,
            "day_start_equity": 100.0,
            "positions": {},
            "pending_order": None,
        })
        exchange = FakeExchange(free_usd=98.1, free_btc=0.0, total_usd=98.1, total_btc=0.0)
        live_execution.process_signal(exchange, "BTC/USD", "BUY", 50000.0)
        self.assertEqual(len(exchange.orders), 1)
        self.assertEqual(exchange.orders[0][2], "buy")


if __name__ == "__main__":
    unittest.main()
