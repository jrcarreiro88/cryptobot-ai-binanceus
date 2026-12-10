import unittest
from candlestick_patterns import detect_patterns, qualify_directional_patterns


def candle(open_, high, low, close, volume=100.0):
    return [0, open_, high, low, close, volume]


class CandlestickPatternTests(unittest.TestCase):
    def names(self, rows):
        return {item["name"] for item in detect_patterns(rows)}

    def test_doji_and_long_legged_doji(self):
        names = self.names([candle(100, 105, 95, 100.01)])
        self.assertIn("doji", names)
        self.assertIn("long_legged_doji", names)

    def test_dragonfly_doji(self):
        self.assertIn("dragonfly_doji", self.names([candle(100, 100.5, 90, 100.02)]))

    def test_gravestone_doji(self):
        self.assertIn("gravestone_doji", self.names([candle(100, 110, 99.5, 100.01)]))

    def test_bullish_engulfing(self):
        self.assertIn("bullish_engulfing", self.names([candle(105, 106, 98, 99), candle(97, 107, 96, 106)]))

    def test_bearish_engulfing(self):
        self.assertIn("bearish_engulfing", self.names([candle(99, 106, 98, 105), candle(107, 108, 97, 98)]))

    def test_inside_and_outside_bar(self):
        inside = [candle(100, 110, 90, 105), candle(103, 108, 95, 106)]
        outside = [candle(100, 110, 90, 105), candle(104, 112, 88, 106)]
        self.assertIn("inside_bar", self.names(inside))
        self.assertIn("outside_bar", self.names(outside))

    def test_morning_star(self):
        rows = [candle(110, 111, 99, 100), candle(99, 102, 98, 100), candle(100, 109, 99, 108)]
        self.assertIn("morning_star", self.names(rows))

    def test_evening_star(self):
        rows = [candle(100, 111, 99, 110), candle(111, 112, 108, 110), candle(110, 111, 101, 102)]
        self.assertIn("evening_star", self.names(rows))

    def test_three_white_soldiers(self):
        rows = [candle(100, 106, 99, 105), candle(104, 111, 103, 110), candle(109, 117, 108, 116)]
        self.assertIn("three_white_soldiers", self.names(rows))

    def test_rising_three_methods(self):
        rows = [
            candle(100, 112, 99, 111), candle(110, 111, 106, 107),
            candle(108, 110, 105, 106), candle(107, 109, 104, 105),
            candle(106, 116, 105, 115),
        ]
        self.assertIn("rising_three_methods", self.names(rows))

    def test_recognition_is_not_a_trade_signal(self):
        results = detect_patterns([candle(100, 110, 90, 100)])
        self.assertTrue(results)
        self.assertTrue(all(item["trade_signal"] is False for item in results))
        self.assertTrue(all("context" in item and "requires_confirmation" in item for item in results))

    def test_invalid_ohlc_is_rejected(self):
        with self.assertRaises(ValueError):
            detect_patterns([candle(100, 95, 90, 101)])

    def test_ccxt_and_mapping_inputs(self):
        array = detect_patterns([candle(100, 105, 95, 100)])
        mapping = detect_patterns([{"open": 100, "high": 105, "low": 95, "close": 100}])
        self.assertEqual([x["name"] for x in array], [x["name"] for x in mapping])


    def test_bullish_reversal_requires_prior_downtrend(self):
        pattern = {"name": "morning_star", "bias": "bullish", "family": "three_candle_reversal", "context": "downtrend"}
        self.assertEqual(qualify_directional_patterns([pattern])["bullish"], ["morning_star"])
        pattern["context"] = "uptrend"
        self.assertEqual(qualify_directional_patterns([pattern])["bullish"], [])

    def test_bearish_reversal_requires_prior_uptrend(self):
        pattern = {"name": "evening_star", "bias": "bearish", "family": "three_candle_reversal", "context": "uptrend"}
        self.assertEqual(qualify_directional_patterns([pattern])["bearish"], ["evening_star"])
        pattern["context"] = "downtrend"
        self.assertEqual(qualify_directional_patterns([pattern])["bearish"], [])

    def test_continuation_requires_same_prior_trend(self):
        bull = {"name": "rising_three_methods", "bias": "bullish", "family": "five_candle_continuation", "context": "uptrend"}
        bear = {"name": "falling_three_methods", "bias": "bearish", "family": "five_candle_continuation", "context": "downtrend"}
        result = qualify_directional_patterns([bull, bear])
        self.assertEqual(result["bullish"], ["rising_three_methods"])
        self.assertEqual(result["bearish"], ["falling_three_methods"])

    def test_indecision_and_context_dependent_patterns_do_not_vote(self):
        rows = [
            {"name": "doji", "bias": "neutral", "family": "indecision", "context": "downtrend"},
            {"name": "dragonfly_doji", "bias": "context_dependent", "family": "indecision", "context": "downtrend"},
            {"name": "advance_block", "bias": "bearish_warning", "family": "three_candle_reversal", "context": "uptrend"},
        ]
        self.assertEqual(qualify_directional_patterns(rows), {"bullish": [], "bearish": []})


if __name__ == "__main__":
    unittest.main()
