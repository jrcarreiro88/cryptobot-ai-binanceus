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
            # BTC 1m Pro must confirm the same direction for BTC entry.
            "1m": {"candle_signal": opposite, "indicators": {},
                   "btc_1m_pro": {"signal": side, "reason": "1m confirmation"}},
        }

    def test_buy_uses_hourly_regime_and_five_minute_trigger(self):
        self.assertEqual(multi_timeframe_decision(self.make_results("BUY"))["signal"], "BUY")

    def test_sell_uses_hourly_regime_and_five_minute_trigger(self):
        self.assertEqual(multi_timeframe_decision(self.make_results("SELL"))["signal"], "SELL")

    def test_one_minute_wait_blocks_btc_buy(self):
        results = self.make_results("BUY")
        results["1m"]["btc_1m_pro"]["signal"] = "WAIT"
        decision = multi_timeframe_decision(results, require_1m_confirmation=True)
        self.assertEqual(decision["signal"], "WAIT")
        self.assertIn("BTC 1m Pro não confirmou BUY", decision["reason"])

    def test_opposite_one_minute_signal_blocks_btc_buy(self):
        results = self.make_results("BUY")
        results["1m"]["btc_1m_pro"]["signal"] = "SELL"
        self.assertEqual(
            multi_timeframe_decision(results, require_1m_confirmation=True)["signal"],
            "WAIT",
        )

    def test_missing_one_minute_pro_blocks_btc_entry(self):
        results = self.make_results("BUY")
        results["1m"].pop("btc_1m_pro")
        decision = multi_timeframe_decision(results, require_1m_confirmation=True)
        self.assertEqual(decision["signal"], "WAIT")
        self.assertIn("BTC 1m Pro indisponível", decision["reason"])

    def test_one_minute_confirmation_is_optional_for_non_btc_symbols(self):
        results = self.make_results("BUY")
        results["1m"]["btc_1m_pro"]["signal"] = "WAIT"
        self.assertEqual(multi_timeframe_decision(results)["signal"], "BUY")

    def test_one_minute_sell_confirmation_is_required(self):
        results = self.make_results("SELL")
        results["1m"]["btc_1m_pro"]["signal"] = "WAIT"
        self.assertEqual(
            multi_timeframe_decision(results, require_1m_confirmation=True)["signal"],
            "WAIT",
        )

    def test_btc_1m_pro_is_primary_trigger_even_when_1m_candle_vote_differs(self):
        results = self.make_results("BUY")
        results["1m"]["candle_signal"] = "SELL"
        decision = multi_timeframe_decision(results, require_1m_confirmation=True)
        self.assertEqual(decision["signal"], "BUY")
        self.assertTrue(decision["one_minute_confirmed"])

    def test_one_minute_volume_can_confirm_entry(self):
        results = self.make_results("BUY")
        results["5m"]["indicators"]["volume_confirmed"] = False
        results["15m"]["indicators"]["volume_confirmed"] = False
        results["1m"]["indicators"]["volume_confirmed"] = True
        decision = multi_timeframe_decision(results, require_1m_confirmation=True)
        self.assertEqual(decision["signal"], "BUY")
        self.assertTrue(decision["volume_confirmed"])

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
