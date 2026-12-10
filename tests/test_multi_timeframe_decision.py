import sys
import types
import unittest

# The decision function is pure; stub the exchange client so tests need no network package.
sys.modules.setdefault("ccxt", types.ModuleType("ccxt"))

from bot import multi_timeframe_decision


class MultiTimeframeDecisionTests(unittest.TestCase):
    def make_results(self, side):
        positive = side == "BUY"
        histogram = 1.0 if positive else -1.0
        rsi = 55.0 if positive else 45.0
        ema9, ema20, close = (102.0, 100.0, 101.0) if positive else (98.0, 100.0, 99.0)
        return {
            "4h": {"candle_signal": "WAIT", "indicators": {"trend": "neutral"}},
            "1h": {"candle_signal": "WAIT", "indicators": {
                "trend": "bullish" if positive else "bearish",
                "macd_histogram": histogram, "rsi14": rsi, "atr14": 120.0
            }},
            "15m": {"candle_signal": "WAIT", "indicators": {
                "macd_histogram": histogram, "rsi14": rsi, "volume_confirmed": False
            }},
            "5m": {"candle_signal": "WAIT", "close": close,
                   "bullish_follow_through": positive,
                   "bearish_follow_through": not positive,
                   "indicators": {"ema9": ema9, "ema20": ema20, "volume_confirmed": False}},
            "1m": {"candle_signal": "WAIT", "indicators": {},
                   "btc_1m_pro": {"signal": "WAIT", "reason": "filters not all met"}},
        }

    def test_buy_on_aligned_trend_momentum_and_ema_trigger(self):
        self.assertEqual(multi_timeframe_decision(self.make_results("BUY"))["signal"], "BUY")

    def test_sell_on_aligned_trend_momentum_and_ema_trigger(self):
        self.assertEqual(multi_timeframe_decision(self.make_results("SELL"))["signal"], "SELL")

    def test_neutral_four_hour_is_allowed_when_one_hour_is_directional(self):
        self.assertEqual(multi_timeframe_decision(self.make_results("BUY"))["signal"], "BUY")

    def test_opposing_four_hour_trend_blocks_buy(self):
        results = self.make_results("BUY")
        results["4h"]["indicators"]["trend"] = "bearish"
        self.assertEqual(multi_timeframe_decision(results)["signal"], "WAIT")

    def test_opposing_one_minute_pro_signal_blocks_buy(self):
        results = self.make_results("BUY")
        results["1m"]["btc_1m_pro"]["signal"] = "SELL"
        self.assertEqual(multi_timeframe_decision(results, require_1m_confirmation=True)["signal"], "WAIT")

    def test_one_minute_wait_does_not_block_buy(self):
        results = self.make_results("BUY")
        results["1m"]["btc_1m_pro"]["signal"] = "WAIT"
        self.assertEqual(multi_timeframe_decision(results, require_1m_confirmation=True)["signal"], "BUY")

    def test_missing_one_minute_pro_does_not_block_buy(self):
        results = self.make_results("BUY")
        results["1m"].pop("btc_1m_pro")
        self.assertEqual(multi_timeframe_decision(results, require_1m_confirmation=True)["signal"], "BUY")

    def test_missing_atr_blocks_entry(self):
        results = self.make_results("BUY")
        results["1h"]["indicators"]["atr14"] = None
        self.assertEqual(multi_timeframe_decision(results)["signal"], "WAIT")

    def test_missing_five_minute_ema_blocks_entry(self):
        results = self.make_results("BUY")
        results["5m"]["indicators"]["ema20"] = None
        self.assertEqual(multi_timeframe_decision(results)["signal"], "WAIT")

    def test_opposing_fifteen_minute_momentum_blocks_entry(self):
        results = self.make_results("BUY")
        results["15m"]["indicators"]["macd_histogram"] = -1.0
        self.assertEqual(multi_timeframe_decision(results)["signal"], "WAIT")

    def test_volume_is_not_a_mandatory_gate(self):
        results = self.make_results("BUY")
        results["5m"]["indicators"]["volume_confirmed"] = False
        results["15m"]["indicators"]["volume_confirmed"] = False
        self.assertEqual(multi_timeframe_decision(results)["signal"], "BUY")

    def test_opposing_confirmed_candlestick_pattern_blocks_buy(self):
        results = self.make_results("BUY")
        results["15m"]["candle_signal"] = "SELL"
        results["15m"]["bearish_patterns"] = ["bearish_engulfing"]
        decision = multi_timeframe_decision(results)
        self.assertEqual(decision["signal"], "WAIT")
        self.assertTrue(decision["candlestick_pattern_veto"]["BUY"])

    def test_opposing_confirmed_candlestick_pattern_blocks_sell(self):
        results = self.make_results("SELL")
        results["5m"]["candle_signal"] = "BUY"
        results["5m"]["bullish_patterns"] = ["bullish_engulfing"]
        decision = multi_timeframe_decision(results)
        self.assertEqual(decision["signal"], "WAIT")
        self.assertTrue(decision["candlestick_pattern_veto"]["SELL"])

    def test_aligned_candlestick_pattern_is_reported_without_being_required(self):
        results = self.make_results("BUY")
        results["15m"]["candle_signal"] = "BUY"
        results["15m"]["bullish_patterns"] = ["morning_star"]
        decision = multi_timeframe_decision(results)
        self.assertEqual(decision["signal"], "BUY")
        self.assertEqual(decision["bullish_pattern_confirmations"], ["15m"])
        self.assertIn("morning_star", decision["candlestick_patterns_by_timeframe"]["15m"]["bullish"])


if __name__ == "__main__":
    unittest.main()
