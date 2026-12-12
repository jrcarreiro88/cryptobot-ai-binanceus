import unittest

from adaptive_market_intelligence import classify_market_regime, allow_long_entry


def candles_from_closes(closes, spread=0.2):
    rows = []
    for i, close in enumerate(closes):
        rows.append([i * 300_000, close, close + spread, close - spread, close, 100.0])
    return rows


class AdaptiveMarketIntelligenceTests(unittest.TestCase):
    def test_uptrend_is_detected_and_allows_long(self):
        rows = candles_from_closes([100.0 + i * 0.15 for i in range(80)])
        regime = classify_market_regime(rows)
        self.assertEqual(regime["regime"], "UPTREND")
        self.assertTrue(allow_long_entry(regime, "LONG", 3, 3)[0])

    def test_downtrend_blocks_spot_buy(self):
        rows = candles_from_closes([120.0 - i * 0.15 for i in range(80)])
        regime = classify_market_regime(rows)
        self.assertEqual(regime["regime"], "DOWNTREND")
        self.assertFalse(allow_long_entry(regime, "LONG", 4, 3)[0])

    def test_sideways_market_is_classified_as_range(self):
        closes = [100.0 + (0.03 if i % 2 else -0.03) for i in range(80)]
        regime = classify_market_regime(candles_from_closes(closes, spread=0.05))
        self.assertEqual(regime["regime"], "RANGE")
        self.assertFalse(allow_long_entry(regime, "LONG", 4, 3)[0])

    def test_extreme_volatility_blocks_entry(self):
        closes = [100.0 + (2.0 if i % 2 else -2.0) for i in range(80)]
        regime = classify_market_regime(candles_from_closes(closes, spread=1.5))
        self.assertEqual(regime["regime"], "VOLATILE")
        self.assertFalse(allow_long_entry(regime, "LONG", 4, 3)[0])

    def test_transition_requires_daily_long_and_full_confluence(self):
        regime = {"regime": "TRANSITION"}
        self.assertFalse(allow_long_entry(regime, "NEUTRAL", 4, 4)[0])
        self.assertFalse(allow_long_entry(regime, "LONG", 3, 3)[0])
        self.assertTrue(allow_long_entry(regime, "LONG", 4, 4)[0])

    def test_insufficient_history_fails_closed(self):
        regime = classify_market_regime(candles_from_closes([100.0 + i for i in range(20)]))
        self.assertEqual(regime["regime"], "UNAVAILABLE")
        self.assertFalse(allow_long_entry(regime, "LONG", 4, 4)[0])


if __name__ == "__main__":
    unittest.main()
