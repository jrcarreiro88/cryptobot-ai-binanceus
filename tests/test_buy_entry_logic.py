import sys
import types
import unittest

# bot.py only needs ccxt when main() creates the exchange; strategy tests do not.
sys.modules.setdefault("ccxt", types.ModuleType("ccxt"))

import bot


class BuyEntryLogicTests(unittest.TestCase):
    def make_frame(self, **overrides):
        frame = {
            "close": 103.0,
            "indicators": {
                "ema9": 101.0,
                "ema9_prev": 100.0,
                "ema20": 102.0,
                "vwap20": 102.0,
                "macd_histogram": 0.5,
                "rsi14": 55.0,
                "atr14": 2.0,
                "trend": "neutral",
                "volume_confirmed": False,
            },
            "bullish_follow_through": True,
            "bearish_follow_through": False,
            "candle_signal": "WAIT",
            "bullish_patterns": [],
            "bearish_patterns": [],
        }
        frame.update(overrides)
        return frame

    def test_weak_bearish_candle_no_longer_vetoes_valid_rebound_buy(self):
        frame = self.make_frame(
            close=101.5,
            candle_signal="SELL",
            bearish_patterns=["upper_wick_rejection"],
        )
        result = bot.multi_timeframe_decision({"1m": frame})
        self.assertEqual(result["signal"], "BUY")
        self.assertIn("reversão confirmada acima da EMA9", result["reason"])
        self.assertIn("zona de desconto", result["reason"])

    def test_strong_bearish_reversal_still_vetoes_buy(self):
        frame = self.make_frame(
            candle_signal="SELL",
            bearish_patterns=["bearish_engulfing"],
        )
        result = bot.multi_timeframe_decision({"1m": frame})
        self.assertEqual(result["signal"], "WAIT")
        self.assertIn("direção contrária", result["reason"])

    def test_rebound_requires_rising_ema9_and_closed_candle_follow_through(self):
        frame = self.make_frame(close=101.5)
        frame["indicators"]["ema9_prev"] = 102.0
        result = bot.multi_timeframe_decision({"1m": frame})
        self.assertEqual(result["signal"], "WAIT")

    def test_early_rising_macd_turn_and_wider_rsi_window_can_trigger_pullback_buy(self):
        frame = self.make_frame(close=102.3)
        frame["indicators"]["macd_histogram"] = -0.10
        frame["indicators"]["macd_histogram_prev"] = -0.20
        frame["indicators"]["rsi14"] = 62.0
        result = bot.multi_timeframe_decision({"1m": frame})
        self.assertEqual(result["signal"], "BUY")

    def test_btc_pro_sell_confirmation_still_blocks_buy(self):
        frame = self.make_frame(btc_1m_pro={"signal": "SELL", "ready": True})
        result = bot.multi_timeframe_decision({"1m": frame})
        self.assertEqual(result["signal"], "WAIT")
        self.assertIn("BTC 1m Pro", result["reason"])


if __name__ == "__main__":
    unittest.main()
