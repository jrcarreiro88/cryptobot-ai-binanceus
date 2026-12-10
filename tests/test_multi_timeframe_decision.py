import sys
import types
import unittest

# The decision function is pure; stub the exchange client so tests need no network package.
sys.modules.setdefault('ccxt', types.ModuleType('ccxt'))

from bot import multi_timeframe_decision


class MultiTimeframeDecisionTests(unittest.TestCase):
    def make_results(self, side):
        momentum = 1.0 if side == "BUY" else -1.0
        rsi = 55.0 if side == "BUY" else 45.0
        opposite = "SELL" if side == "BUY" else "BUY"
        return {
            "4h": {"candle_signal": "WAIT", "indicators": {"trend": "neutral"}},
            "1h": {"candle_signal": "WAIT", "indicators": {
                "trend": "bullish" if side == "BUY" else "bearish",
                "macd_histogram": momentum, "rsi14": rsi, "atr14": 120.0
            }},
            "15m": {"candle_signal": "WAIT", "indicators": {
                "macd_histogram": momentum, "rsi14": rsi, "volume_confirmed": False
            }},
            "5m": {"candle_signal": side, "indicators": {"volume_confirmed": True}},
            # 1m Pro is retained for diagnostics, but no longer vetoes the trend setup.
            "1m": {"candle_signal": opposite, "indicators": {},
                   "btc_1m_pro": {"signal": "WAIT", "reason": "strict legacy filter"}},
        }

    def test_buy_uses_hourly_regime_and_five_minute_trigger(self):
        self.assertEqual(multi_timeframe_decision(self.make_results("BUY"))["signal"], "BUY")

    def test_sell_uses_hourly_regime_and_five_minute_trigger(self):
        self.assertEqual(multi_timeframe_decision(self.make_results("SELL"))["signal"], "SELL")

    def test_opposing_four_hour_trend_blocks_buy(self):
        results = self.make_results("BUY")
        results["4h"]["indicators"]["trend"] = "bearish"
        self.assertEqual(multi_timeframe_decision(results)["signal"], "WAIT")

    def test_opposing_fifteen_minute_candle_blocks_buy(self):
        results = self.make_results("BUY")
        results["15m"]["candle_signal"] = "SELL"
        self.assertEqual(multi_timeframe_decision(results)["signal"], "WAIT")

    def test_missing_atr_blocks_new_entry(self):
        results = self.make_results("BUY")
        results["1h"]["indicators"]["atr14"] = None
        self.assertEqual(multi_timeframe_decision(results)["signal"], "WAIT")

    def test_missing_volume_blocks_new_entry(self):
        results = self.make_results("BUY")
        results["5m"]["indicators"]["volume_confirmed"] = False
        self.assertEqual(multi_timeframe_decision(results)["signal"], "WAIT")


if __name__ == "__main__":
    unittest.main()
