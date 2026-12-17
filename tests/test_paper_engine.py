import tempfile
import unittest
from pathlib import Path

from paper_engine import PaperEngine


def candle(open_time, open_price=100.0, high=None, low=None, close=100.0):
    high = max(open_price, close) + 2.0 if high is None else high
    low = min(open_price, close) - 2.0 if low is None else low
    return [open_time, open_price, high, low, close, 10.0]


def buy_analysis(_five, _fifteen, _daily):
    return {
        "signal": "BUY", "entry_price": 100.0, "stop_price": 90.0,
        "target_price": 120.0, "setup_type": "TEST_SETUP",
        "reward_risk": 2.0, "confluence_score": 3, "required_confluences": 3,
    }


def hold_runner(_candles, _state):
    return {"decision": "HOLD", "reason": "No confirmed reversal.",
            "ready": True, "state": {"highest_close": 100.0, "last_bar_open_time_ms": 0}}


def sell_runner(_candles, _state):
    return {"decision": "SELL", "reason": "Confirmed reversal.",
            "ready": True, "state": {"highest_close": 100.0, "last_bar_open_time_ms": 0}}


class PaperEngineTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "paper.sqlite3"

    def tearDown(self):
        self.temp_dir.cleanup()

    def engine(self, analyzer=buy_analysis, runner=hold_runner):
        return PaperEngine(self.db_path, initial_equity=1000.0, fee_rate=0.001,
                           slippage=0.001, position_fraction=0.5,
                           analyzer=analyzer, runner=runner)

    def test_buy_signal_is_queued_and_filled_at_next_bar_open(self):
        engine = self.engine()
        first = engine.process_closed_candles([candle(0)], [candle(0)], [candle(0)])
        self.assertEqual(first["intent"], "BUY")
        self.assertEqual(first["events"][0]["type"], "ENTRY_QUEUED")
        self.assertIsNone(engine.snapshot()["position"])

        second = engine.process_closed_candles(
            [candle(0), candle(300000, open_price=105.0)], [candle(0)], [candle(0)]
        )
        position = engine.snapshot()["position"]
        self.assertEqual(second["events"][0]["type"], "ENTRY_FILLED")
        self.assertAlmostEqual(position["entry_price"], 105.105)
        self.assertGreater(position["quantity"], 0)

    def test_entry_is_cancelled_when_next_open_gaps_above_target(self):
        engine = self.engine()
        engine.process_closed_candles([candle(0)], [candle(0)], [candle(0)])
        result = engine.process_closed_candles(
            [candle(0), candle(300000, open_price=125.0)],
            [candle(0)], [candle(0)]
        )
        snapshot = engine.snapshot()
        self.assertEqual(result["events"][0]["type"], "ENTRY_CANCELLED")
        self.assertIsNone(snapshot["position"])
        self.assertIsNone(snapshot["pending_entry"])
        self.assertEqual(len(snapshot["trades"]), 0)

    def test_entry_is_cancelled_when_next_open_gaps_below_stop(self):
        engine = self.engine()
        engine.process_closed_candles([candle(0)], [candle(0)], [candle(0)])
        result = engine.process_closed_candles(
            [candle(0), candle(300000, open_price=85.0)],
            [candle(0)], [candle(0)]
        )
        self.assertEqual(result["events"][0]["type"], "ENTRY_CANCELLED")
        self.assertIsNone(engine.snapshot()["position"])

    def test_reprocessing_same_closed_candle_is_idempotent(self):
        calls = []
        def analyzer(*args):
            calls.append(1)
            return {"signal": "HOLD", "reason": "No setup."}

        engine = self.engine(analyzer=analyzer)
        engine.process_closed_candles([candle(0)], [candle(0)], [candle(0)])
        duplicate = engine.process_closed_candles([candle(0)], [candle(0)], [candle(0)])
        self.assertTrue(duplicate["duplicate"])
        self.assertEqual(len(calls), 1)

    def test_pending_entry_survives_engine_restart(self):
        self.engine().process_closed_candles([candle(0)], [candle(0)], [candle(0)])
        restarted = self.engine()
        restarted.process_closed_candles(
            [candle(0), candle(300000, open_price=103.0)], [candle(0)], [candle(0)]
        )
        self.assertAlmostEqual(restarted.snapshot()["position"]["entry_price"], 103.103)

    def test_sell_closes_position_and_realizes_fees_and_slippage(self):
        engine = self.engine()
        engine.process_closed_candles([candle(0)], [candle(0)], [candle(0)])
        engine.process_closed_candles(
            [candle(0), candle(300000)], [candle(0)], [candle(0)]
        )
        engine.runner = sell_runner
        result = engine.process_closed_candles(
            [candle(0), candle(300000), candle(600000, open_price=110.0, close=110.0)],
            [candle(0)], [candle(0)]
        )
        snapshot = engine.snapshot()
        self.assertEqual(result["events"][-1]["type"], "POSITION_CLOSED")
        self.assertIsNone(snapshot["position"])
        self.assertEqual(len(snapshot["trades"]), 1)
        self.assertLess(snapshot["trades"][0]["net_pnl"], snapshot["trades"][0]["gross_pnl"])
        self.assertGreater(snapshot["trades"][0]["fees"], 0)

    def test_engine_rejects_empty_closed_candle_input(self):
        with self.assertRaisesRegex(ValueError, "5m"):
            self.engine().process_closed_candles([], [], [])

    def test_higher_timeframe_candles_closing_after_decision_are_excluded(self):
        observed = []

        def analyzer(five, fifteen, daily):
            observed.append((len(five), len(fifteen), len(daily)))
            return {"signal": "HOLD", "reason": "No setup."}

        engine = self.engine(analyzer=analyzer)
        # The 5m bar closes at 599999ms; these 15m and daily bars close later.
        engine.process_closed_candles(
            [candle(300000)], [candle(0)], [candle(0)]
        )
        self.assertEqual(observed, [(1, 0, 0)])


if __name__ == "__main__":
    unittest.main()
