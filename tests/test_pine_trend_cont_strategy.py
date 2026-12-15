import unittest

from pine_trend_cont_strategy import STRATEGY_ID, signal_at


def make_fixture():
    candles = [
        [index * 60_000, 100.0, 100.8, 99.8, 100.3, 100.0]
        for index in range(31)
    ]
    # Previous candle retests the fast EMA and the current candle breaks its high.
    candles[-2] = [29 * 60_000, 100.0, 100.5, 100.0, 100.3, 100.0]
    candles[-1] = [30 * 60_000, 100.4, 101.2, 100.3, 101.0, 106.0]

    indicators = {
        "ema_fast": [100.0] * 31,
        "ema_slow": [100.2] * 31,
        "rsi": [60.0] * 31,
        "volume": [100.0] * 31,
        "volume_average": [100.0] * 31,
        "atr": [2.0] * 31,
        "mid_line": [100.2] * 31,
        "close": [100.3] * 31,
    }
    indicators["ema_fast"][-2] = 100.5
    indicators["ema_fast"][-1] = 100.7
    indicators["ema_slow"][-2] = 100.3
    indicators["ema_slow"][-1] = 100.4
    indicators["close"][-1] = 101.0
    indicators["volume"][-1] = 106.0
    return candles, indicators


class PineTrendContinuationTests(unittest.TestCase):
    def test_valid_uptrend_pullback_reclaim_creates_long_plan(self):
        candles, indicators = make_fixture()
        result = signal_at(candles, indicators, len(candles) - 1)

        self.assertIsNotNone(result)
        self.assertEqual(result["strategy"], STRATEGY_ID)
        self.assertEqual(result["setup_type"], "PULLBACK_CONTINUATION")
        self.assertAlmostEqual(result["reference_entry"], 101.0)
        self.assertAlmostEqual(result["stop"], 100.0)
        self.assertAlmostEqual(result["target"], 103.0)
        self.assertAlmostEqual(result["breakeven_trigger"], 102.0)
        self.assertTrue(result["diagnostics"]["trend_aligned"])
        self.assertTrue(result["diagnostics"]["bullish_resume"])
        self.assertTrue(result["diagnostics"]["volume_ok"])

    def test_volume_threshold_is_inclusive_at_one_times_sma20(self):
        candles, indicators = make_fixture()
        indicators["volume"][-1] = 100.0
        self.assertIsNotNone(signal_at(candles, indicators, len(candles) - 1))

        candles, indicators = make_fixture()
        indicators["volume"][-1] = 99.99
        self.assertIsNone(signal_at(candles, indicators, len(candles) - 1))

    def test_rsi_boundaries_50_and_68_are_inclusive(self):
        for boundary in (50.0, 68.0):
            candles, indicators = make_fixture()
            indicators["rsi"][-1] = boundary
            with self.subTest(boundary=boundary):
                self.assertIsNotNone(signal_at(candles, indicators, len(candles) - 1))

        for outside in (49.99, 68.01):
            candles, indicators = make_fixture()
            indicators["rsi"][-1] = outside
            with self.subTest(outside=outside):
                self.assertIsNone(signal_at(candles, indicators, len(candles) - 1))

    def test_no_signal_without_ema_alignment_or_rising_fast_ema(self):
        candles, indicators = make_fixture()
        indicators["ema_slow"][-1] = indicators["ema_fast"][-1]
        self.assertIsNone(signal_at(candles, indicators, len(candles) - 1))

        candles, indicators = make_fixture()
        indicators["ema_fast"][-1] = indicators["ema_fast"][-2]
        self.assertIsNone(signal_at(candles, indicators, len(candles) - 1))

    def test_no_signal_without_previous_pullback_or_bullish_breakout(self):
        candles, indicators = make_fixture()
        candles[-2][3] = 101.0
        candles[-1][1] = 100.8
        candles[-1][3] = 100.8
        self.assertIsNone(signal_at(candles, indicators, len(candles) - 1))

        candles, indicators = make_fixture()
        candles[-1][4] = candles[-2][2]
        indicators["close"][-1] = candles[-1][4]
        self.assertIsNone(signal_at(candles, indicators, len(candles) - 1))


if __name__ == "__main__":
    unittest.main()
