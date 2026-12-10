import sys
import types
import unittest

# The decision function is pure; stub the exchange client so tests need no network package.
sys.modules.setdefault("ccxt", types.ModuleType("ccxt"))

from bot import multi_timeframe_decision, should_process_closed_candle, mark_closed_candle_processed, closed_ohlcv_candles


class OneMinuteDecisionTests(unittest.TestCase):
    def make_results(self, side):
        positive = side == "BUY"
        return {
            "1m": {
                "close": 100.1 if positive else 99.0,
                "candle_signal": "WAIT",
                "bullish_follow_through": positive,
                "bearish_follow_through": False,
                "bullish_patterns": [],
                "bearish_patterns": [],
                "advanced_patterns": [],
                "indicators": {
                    "ema9": 100.0 if positive else 98.0,
                    "ema9_prev": 99.8 if positive else 98.2,
                    "ema20": 100.2,
                    "vwap20": 100.2 if positive else 100.0,
                    "macd_histogram": 1.0 if positive else -1.0,
                    "rsi14": 55.0 if positive else 45.0,
                    "atr14": 2.0,
                    "trend": "bullish" if positive else "bearish",
                    "volume_confirmed": False,
                },
                "btc_1m_pro": {"signal": "WAIT", "reason": "filters not all met"},
            }
        }

    def test_buy_uses_only_one_minute_data(self):
        self.assertEqual(multi_timeframe_decision(self.make_results("BUY"))["signal"], "BUY")

    def test_buy_chasing_extended_rally_is_blocked(self):
        results = self.make_results("BUY")
        results["1m"]["close"] = 103.0
        results["1m"]["indicators"]["ema9"] = 102.8
        results["1m"]["indicators"]["ema9_prev"] = 102.7
        results["1m"]["indicators"]["ema20"] = 100.0
        results["1m"]["indicators"]["vwap20"] = 100.0
        self.assertEqual(multi_timeframe_decision(results)["signal"], "WAIT")

    def test_sell_uses_only_one_minute_data(self):
        self.assertEqual(multi_timeframe_decision(self.make_results("SELL"))["signal"], "SELL")

    def test_missing_higher_timeframes_do_not_block_one_minute_entry(self):
        self.assertEqual(multi_timeframe_decision(self.make_results("BUY"))["signal"], "BUY")

    def test_missing_one_minute_data_blocks_entry(self):
        self.assertEqual(multi_timeframe_decision({})["signal"], "WAIT")

    def test_opposing_one_minute_pro_signal_blocks_buy(self):
        results = self.make_results("BUY")
        results["1m"]["btc_1m_pro"]["signal"] = "SELL"
        self.assertEqual(multi_timeframe_decision(results)["signal"], "WAIT")

    def test_one_minute_pro_wait_does_not_block_buy(self):
        results = self.make_results("BUY")
        results["1m"]["btc_1m_pro"]["signal"] = "WAIT"
        self.assertEqual(multi_timeframe_decision(results)["signal"], "BUY")

    def test_opposing_confirmed_candlestick_blocks_buy(self):
        results = self.make_results("BUY")
        results["1m"]["candle_signal"] = "SELL"
        results["1m"]["bearish_patterns"] = ["bearish_engulfing"]
        decision = multi_timeframe_decision(results)
        self.assertEqual(decision["signal"], "WAIT")
        self.assertTrue(decision["candlestick_pattern_veto"]["BUY"])

    def test_opposing_confirmed_candlestick_blocks_sell(self):
        results = self.make_results("SELL")
        results["1m"]["candle_signal"] = "BUY"
        results["1m"]["bullish_patterns"] = ["bullish_engulfing"]
        decision = multi_timeframe_decision(results)
        self.assertEqual(decision["signal"], "WAIT")
        self.assertTrue(decision["candlestick_pattern_veto"]["SELL"])

    def test_missing_one_minute_atr_blocks_entry(self):
        results = self.make_results("BUY")
        results["1m"]["indicators"]["atr14"] = None
        self.assertEqual(multi_timeframe_decision(results)["signal"], "WAIT")

    def test_missing_one_minute_ema_blocks_entry(self):
        results = self.make_results("BUY")
        results["1m"]["indicators"]["ema20"] = None
        results["1m"]["indicators"]["vwap20"] = None
        self.assertEqual(multi_timeframe_decision(results)["signal"], "WAIT")

    def test_volume_is_not_a_mandatory_gate(self):
        results = self.make_results("BUY")
        results["1m"]["indicators"]["volume_confirmed"] = False
        self.assertEqual(multi_timeframe_decision(results)["signal"], "BUY")

    def test_candle_cursor_processes_new_closed_candle_once(self):
        state = {}
        self.assertTrue(should_process_closed_candle(state, "BTC/USD", 180))
        mark_closed_candle_processed(state, "BTC/USD", 180)
        self.assertFalse(should_process_closed_candle(state, "BTC/USD", 180))
        self.assertTrue(should_process_closed_candle(state, "BTC/USD", 240))

    def test_candle_cursor_is_independent_per_symbol(self):
        state = {}
        mark_closed_candle_processed(state, "BTC/USD", 180)
        self.assertTrue(should_process_closed_candle(state, "ETH/USD", 180))
        self.assertFalse(should_process_closed_candle(state, "BTC/USD", 180))

    def test_candle_cursor_reads_legacy_btc_state(self):
        state = {"last_processed_candle_time": 180}
        self.assertFalse(should_process_closed_candle(state, "BTC/USD", 180))
        self.assertTrue(should_process_closed_candle(state, "BTC/USD", 240))

    def test_closed_candle_filter_keeps_latest_completed_bar(self):
        candles = [
            [60_000, 1, 2, 0.5, 1.5, 10],
            [120_000, 1.5, 2.5, 1, 2, 12],
            [180_000, 2, 3, 1.5, 2.5, 8],
        ]
        closed = closed_ohlcv_candles(candles, timeframe_ms=60_000, now_ms=180_000)
        self.assertEqual([row[0] for row in closed], [60_000, 120_000])

    def test_closed_candle_filter_does_not_require_an_open_row_at_end(self):
        candles = [
            [60_000, 1, 2, 0.5, 1.5, 10],
            [120_000, 1.5, 2.5, 1, 2, 12],
        ]
        closed = closed_ohlcv_candles(candles, timeframe_ms=60_000, now_ms=180_000)
        self.assertEqual(len(closed), 2)


if __name__ == "__main__":
    unittest.main()
