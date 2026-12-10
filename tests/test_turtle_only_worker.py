import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


MODULE_PATH = Path(__file__).resolve().parents[1] / "turtle_only" / "main.py"
SPEC = importlib.util.spec_from_file_location("turtle_only_main", MODULE_PATH)
worker = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(worker)


class FakeExchange:
    def __init__(self, last=51000):
        self.markets = {"BTC/USD": {}}
        self.last = last

    def milliseconds(self):
        return 200 * 86_400_000

    def fetch_ohlcv(self, symbol, timeframe, limit):
        rows = []
        for i in range(100):
            close = 50000 + i * 10
            rows.append([i * 86_400_000, close - 5, close + 20, close - 20, close, 100])
        return rows

    def fetch_ticker(self, symbol):
        return {"last": self.last}

    def market(self, symbol):
        return {
            "symbol": "BTC/USD", "base": "BTC", "quote": "USD",
            "info": {
                "status": "TRADING", "baseAsset": "BTC", "quoteAsset": "USD",
                "orderTypes": ["MARKET"], "isSpotTradingAllowed": True,
                "filters": [
                    {"filterType": "MARKET_LOT_SIZE", "minQty": "0.000001",
                     "maxQty": "10", "stepSize": "0.000001"},
                    {"filterType": "MIN_NOTIONAL", "minNotional": "1", "applyToMarket": True},
                    {"filterType": "PRICE_FILTER", "tickSize": "0.01"},
                ],
            },
        }


class TurtleOnlyWorkerTests(unittest.TestCase):
    def test_live_mode_fails_closed_before_exchange_creation(self):
        with patch.dict(os.environ, {"TURTLE_LIVE_TRADING": "true"}, clear=False):
            with patch.object(worker.ccxt, "binanceus", create=True) as factory:
                with self.assertRaisesRegex(RuntimeError, "LIVE bloqueado"):
                    worker.main()
                factory.assert_not_called()

    def test_paper_mode_must_be_explicitly_enabled(self):
        with patch.dict(os.environ, {
            "TURTLE_LIVE_TRADING": "false",
            "TURTLE_PAPER_TRADING": "false",
        }, clear=False):
            with self.assertRaisesRegex(RuntimeError, "PAPER_TRADING=true"):
                worker.main()

    def test_pristine_legacy_state_migrates_to_configured_25_usd(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "turtle_only_state.json"
            original = worker.STATE_PATH
            try:
                worker.STATE_PATH = path
                state = worker.turtle_trading.initial_state(100)
                worker._save_state(state)
                loaded = worker._load_state()
                self.assertEqual(loaded["cash_usd"], 25)
                self.assertTrue(loaded["paper_starting_cash_migrated"])
                self.assertEqual(loaded["version"], 2)
            finally:
                worker.STATE_PATH = original

    def test_state_with_position_and_history_is_never_reset(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "turtle_only_state.json"
            original = worker.STATE_PATH
            try:
                worker.STATE_PATH = path
                state = worker.turtle_trading.initial_state(100)
                state["cash_usd"] = 90
                state["position"] = {"qty": 0.0002, "cost_usd": 10}
                state["trades"] = [{"net_pnl_usd": -1}]
                worker._save_state(state)
                loaded = worker._load_state()
                self.assertEqual(loaded["cash_usd"], 90)
                self.assertEqual(loaded["position"]["qty"], 0.0002)
                self.assertEqual(len(loaded["trades"]), 1)
            finally:
                worker.STATE_PATH = original

    def test_daily_loss_breaker_blocks_new_entries(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "turtle_only_state.json"
            original = worker.STATE_PATH
            original_day = worker._utc_day
            try:
                worker.STATE_PATH = path
                worker._utc_day = lambda: "2026-12-10"
                state = worker.turtle_trading.initial_state(25)
                state["cash_usd"] = 14
                state["paper_starting_cash_migrated"] = True
                state["daily_guard"] = {
                    "day": "2026-12-10", "start_equity_usd": 25, "halted": False
                }
                worker._save_state(state)
                worker.run_once(FakeExchange(last=52000))
                loaded = json.loads(path.read_text())
                self.assertTrue(loaded["daily_guard"]["halted"])
                self.assertEqual(loaded["daily_guard"]["halt_reason"], "MAX_DAILY_LOSS")
                self.assertFalse(loaded["position"])
            finally:
                worker.STATE_PATH = original
                worker._utc_day = original_day

    def test_paper_cycle_uses_turtle_engine_and_persists_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "turtle_only_state.json"
            original = worker.STATE_PATH
            try:
                worker.STATE_PATH = path
                worker.run_once(FakeExchange())
                self.assertTrue(path.exists())
                self.assertEqual(worker._load_state()["version"], 2)
            finally:
                worker.STATE_PATH = original


if __name__ == "__main__":
    unittest.main()
