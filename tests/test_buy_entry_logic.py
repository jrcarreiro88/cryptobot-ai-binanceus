import sys
import types
import unittest

sys.modules.setdefault("ccxt", types.ModuleType("ccxt"))

from bot import multi_timeframe_decision


class CciStrategyReplacesLegacyEntryFilters(unittest.TestCase):
    def make_results(self, average):
        return {"1m": {"close": 97.0 if average <= -170 else (103.0 if average >= 100 else 100.0), "bullish_follow_through": False,
                       "bearish_follow_through": True,
                       "candle_signal": "SELL",
                       "bearish_patterns": ["bearish_engulfing"],
                       "btc_1m_pro": {"signal": "SELL"},
                       "indicators": {"cci14": average, "cci_average": average,
                                      "cci_average_type": "SMA", "atr14": 1.0,
                                      "bollinger_mid": 100.0, "bollinger_lower": 98.0,
                                      "bollinger_upper": 102.0, "bollinger_mult": 2.6,
                                      "trend": "neutral"}}}

    def test_cci_buy_is_not_overridden_by_legacy_macd_or_candle_filters(self):
        self.assertEqual(multi_timeframe_decision(self.make_results(-175))["signal"], "BUY")

    def test_cci_exit_is_not_overridden_by_legacy_indicators(self):
        self.assertEqual(multi_timeframe_decision(self.make_results(105))["signal"], "SELL")

    def test_cci_wait_region_ignores_legacy_buy_or_sell_votes(self):
        self.assertEqual(multi_timeframe_decision(self.make_results(0))["signal"], "WAIT")


if __name__ == "__main__":
    unittest.main()
