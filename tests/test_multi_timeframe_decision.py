import sys
import types
import unittest

# The decision function is pure; stub the exchange client so tests need no network package.
sys.modules.setdefault('ccxt', types.ModuleType('ccxt'))

from bot import multi_timeframe_decision


class MultiTimeframeDecisionTests(unittest.TestCase):
    def make_results(self, side):
        opposite = "SELL" if side == "BUY" else "BUY"
        momentum = 1.0 if side == "BUY" else -1.0
        rsi = 55.0 if side == "BUY" else 45.0
        return {
            "4h": {"candle_signal": "WAIT", "indicators": {"trend": "neutral"}},
            "1h": {"candle_signal": "WAIT", "indicators": {"trend": "neutral"}},
            "15m": {"candle_signal": "WAIT", "indicators": {}},
            "5m": {"candle_signal": side, "indicators": {
                "volume_confirmed": True, "macd_histogram": momentum, "rsi14": rsi
            }},
            "1m": {"candle_signal": side, "indicators": {
                "volume_confirmed": False, "macd_histogram": -momentum, "rsi14": rsi
            }, "btc_1m_pro": {"signal": side, "reason": "test confirmation"}},
        }

    def test_buy_can_pass_with_neutral_higher_timeframes_and_one_volume_frame(self):
        result = multi_timeframe_decision(self.make_results("BUY"))
        self.assertEqual(result["signal"], "BUY")

    def test_sell_can_pass_with_neutral_higher_timeframes_and_one_volume_frame(self):
        result = multi_timeframe_decision(self.make_results("SELL"))
        self.assertEqual(result["signal"], "SELL")

    def test_opposing_higher_timeframe_blocks_buy(self):
        results = self.make_results("BUY")
        results["4h"]["indicators"]["trend"] = "bearish"
        result = multi_timeframe_decision(results)
        self.assertEqual(result["signal"], "WAIT")

    def test_opposing_15m_blocks_buy(self):
        results = self.make_results("BUY")
        results["15m"]["candle_signal"] = "SELL"
        result = multi_timeframe_decision(results)
        self.assertEqual(result["signal"], "WAIT")

    def test_5m_and_1m_must_agree(self):
        results = self.make_results("BUY")
        results["1m"]["candle_signal"] = "SELL"
        result = multi_timeframe_decision(results)
        self.assertEqual(result["signal"], "WAIT")


if __name__ == "__main__":
    unittest.main()
