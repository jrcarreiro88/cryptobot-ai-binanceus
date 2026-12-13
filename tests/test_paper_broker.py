from __future__ import annotations

import os
import sqlite3
import tempfile
import time
import unittest
from decimal import Decimal
from pathlib import Path

import live_trader
from paper_broker import PaperSimBroker


class FakeMarketFeed:
    def __init__(self) -> None:
        now = int(time.time() * 1000)
        self.price = Decimal("100000.00")
        self.closed_candle = [now - 120_000, 100000.0, 100500.0, 99500.0, 100000.0, 10.0]
        self.open_candle = [now - 60_000, 100000.0, 100500.0, 99500.0, 100000.0, 5.0]

    def sync_time(self) -> None:
        return None

    def exchange_info(self) -> dict:
        return {
            "symbol": "BTCUSD",
            "tick_size": Decimal("0.01"),
            "step_size": Decimal("0.00001"),
            "min_qty": Decimal("0.00001"),
            "market_step_size": Decimal("0.00001"),
            "market_min_qty": Decimal("0.00001"),
            "market_max_qty": Decimal("100"),
            "min_notional": Decimal("10.00"),
            "market_max_notional": None,
            "permission_sets": [],
            "max_asset_limits": {},
        }

    def klines(self, interval: str, limit: int = 120) -> list[list]:
        if limit >= 2:
            return [list(self.closed_candle), list(self.open_candle)]
        return [list(self.closed_candle)]

    def ticker_price(self) -> Decimal:
        return self.price


class TestPaperBrokerAndSafety(unittest.TestCase):
    def setUp(self) -> None:
        self.old_db_path = live_trader.DB_PATH
        self.old_env = {
            key: os.environ.get(key)
            for key in (
                "BOT_MODE", "DRY_RUN", "LIVE_TRADING_ENABLED",
                "LIVE_STRATEGY_ENABLED", "PAPER_STRATEGY_ENABLED",
                "COMPOUND_ALLOC_PCT", "RISK_PER_TRADE_PCT", "MAX_DAILY_LOSS_PCT",
            )
        }
        os.environ.update({
            "BOT_MODE": "paper",
            "DRY_RUN": "false",
            "LIVE_TRADING_ENABLED": "false",
            "LIVE_STRATEGY_ENABLED": "false",
            "PAPER_STRATEGY_ENABLED": "true",
            "COMPOUND_ALLOC_PCT": "0.95",
            "RISK_PER_TRADE_PCT": "0.02",
            "MAX_DAILY_LOSS_PCT": "0.05",
        })
        self.temp_dir = tempfile.TemporaryDirectory()
        live_trader.DB_PATH = Path(self.temp_dir.name) / "paper.sqlite3"
        self.con = live_trader.init_db()
        self.feed = FakeMarketFeed()
        self.rules = self.feed.exchange_info()
        self.broker = PaperSimBroker(
            self.con, self.feed,
            initial_cash=Decimal("20.00"),
            fee_rate=Decimal("0"),
        )
        self.broker.rules = self.rules

    def tearDown(self) -> None:
        self.con.close()
        live_trader.DB_PATH = self.old_db_path
        self.temp_dir.cleanup()
        for key, value in self.old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def test_blocks_all_mutating_calls_in_paper(self) -> None:
        real_client = live_trader.BinanceUS("fake_key", "fake_secret")
        calls = (
            lambda: real_client.test_market_buy(Decimal("10")),
            lambda: real_client.market_buy(Decimal("10"), "paper-block-buy"),
            lambda: real_client.market_sell(Decimal("0.0001"), "paper-block-sell"),
            lambda: real_client.create_oco_sell(
                Decimal("0.0001"), Decimal("105000"), Decimal("98000"), "paper-block-oco"
            ),
            lambda: real_client.cancel_oco("paper-block-oco"),
        )
        for call in calls:
            with self.subTest(call=call), self.assertRaisesRegex(RuntimeError, "SECURITY_BLOCK"):
                call()

    def test_sqlite_restart_preserves_ledger_and_position(self) -> None:
        buy = self.broker.market_buy(Decimal("19.00"), "paper-restart-buy")
        qty = Decimal(str(buy["executedQty"]))
        oco = self.broker.create_oco_sell(
            qty, Decimal("105000"), Decimal("98000"), "oco-restart-1"
        )
        self.assertEqual(oco["listOrderStatus"], "EXECUTING")
        before_btc = self.broker.free_balance(self.broker.account(), "BTC")
        before_ledger_created_at = self.broker._load_ledger()["created_at_ms"]
        self.con.close()

        self.con = sqlite3.connect(live_trader.DB_PATH, timeout=30)
        restarted = PaperSimBroker(
            self.con, self.feed,
            initial_cash=Decimal("20.00"),
            fee_rate=Decimal("0"),
        )
        restarted.rules = self.rules
        self.assertEqual(restarted.free_balance(restarted.account(), "BTC"), before_btc)
        self.assertEqual(restarted.free_balance(restarted.account(), "USD"), Decimal("1.00"))
        self.assertEqual(
            restarted._load_ledger()["created_at_ms"], before_ledger_created_at
        )
        self.assertEqual(restarted.get_oco("oco-restart-1")["listOrderStatus"], "EXECUTING")

    def test_maybe_enter_compounding_budget(self) -> None:
        state = live_trader.load_state(self.con)
        signal = {
            "signal": "BUY",
            "trading_date": "2026-12-13",
            "allow_multiple_daily": True,
            "entry_price": 100000.0,
            "stop_price": 99000.0,
            "target_price": 102000.0,
            "risk_distance": 1000.0,
            "reward_distance": 2000.0,
            "atr14": 500.0,
            "fair_price": 100000.0,
            "setup_type": "PAPER_TEST",
        }

        live_trader.maybe_enter(
            self.broker, self.con, state, self.rules, signal, bar=1
        )
        state = live_trader.load_state(self.con)
        self.assertIsNotNone(state["position"])
        first_cost = Decimal(str(state["position"]["quoteCost"]))
        self.assertEqual(first_cost, Decimal("19.00"))

        self.broker.cancel_oco(state["position"]["oco_client_id"])
        self.feed.price = Decimal("200000.00")
        btc_qty = Decimal(str(state["position"]["qty"]))
        self.broker.market_sell(btc_qty, "sell-compound-1")
        state["position"] = None
        live_trader.save_state(self.con, state)

        signal["entry_price"] = 200000.0
        signal["stop_price"] = 198000.0
        signal["target_price"] = 204000.0
        signal["risk_distance"] = 2000.0
        signal["reward_distance"] = 4000.0
        live_trader.maybe_enter(
            self.broker, self.con, state, self.rules, signal, bar=2
        )
        state = live_trader.load_state(self.con)
        self.assertIsNotNone(state["position"])
        second_cost = Decimal(str(state["position"]["quoteCost"]))
        self.assertGreater(second_cost, first_cost)
        self.assertEqual(second_cost, Decimal("36.00"))

    def test_stop_loss_priority_on_same_closed_candle(self) -> None:
        buy = self.broker.market_buy(Decimal("19.00"), "paper-stop-priority-buy")
        qty = Decimal(str(buy["executedQty"]))
        self.broker.create_oco_sell(
            qty, Decimal("105000"), Decimal("98000"), "oco-stop-priority"
        )
        self.feed.closed_candle = [
            int(time.time() * 1000) - 120_000,
            100000.0, 106000.0, 97500.0, 101000.0, 20.0,
        ]
        result = self.broker.get_oco("oco-stop-priority")
        self.assertEqual(result["listOrderStatus"], "ALL_DONE")
        reports = {
            report["type"]: report
            for report in result["orderReports"]
        }
        self.assertEqual(reports["STOP_LOSS"]["status"], "FILLED")
        self.assertEqual(reports["LIMIT_MAKER"]["status"], "CANCELED")

    def test_oco_ignores_unclosed_candle_and_blocks_oversell(self) -> None:
        buy = self.broker.market_buy(Decimal("19.00"), "paper-oversell-buy")
        qty = Decimal(str(buy["executedQty"]))
        self.broker.create_oco_sell(
            qty, Decimal("105000"), Decimal("98000"), "oco-oversell"
        )
        self.feed.closed_candle = [
            int(time.time() * 1000) - 120_000,
            100000.0, 100500.0, 99500.0, 100000.0, 10.0,
        ]
        self.feed.open_candle = [
            int(time.time() * 1000) - 60_000,
            100000.0, 101000.0, 95000.0, 97000.0, 5.0,
        ]
        self.assertEqual(
            self.broker.get_oco("oco-oversell")["listOrderStatus"], "EXECUTING"
        )

        self.broker.market_sell(qty, "paper-emergency-sell")
        self.feed.closed_candle = [
            int(time.time() * 1000) - 120_000,
            100000.0, 101000.0, 95000.0, 97000.0, 10.0,
        ]
        result = self.broker.get_oco("oco-oversell")
        self.assertEqual(result["listOrderStatus"], "REJECT")
        self.assertEqual(
            self.broker.free_balance(self.broker.account(), "BTC"), Decimal("0")
        )


if __name__ == "__main__":
    unittest.main()
