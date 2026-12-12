import unittest
from unittest.mock import patch

from pine_scalping_strategy import analyze


class PineSpotScalpingTests(unittest.TestCase):
    def _bullish_fixture(self):
        rows = [[i, 9.8, 10.2, 9.7, 10.0, 100.0] for i in range(30)]
        fake = {
            "ema_fast": [9.0] * 29 + [9.4],
            "ema_slow": [9.2] * 30,
            "rsi": [60.0] * 30,
            "volume": [130.0] * 30,
            "volume_average": [100.0] * 30,
            "atr": [2.0] * 30,
            "close": [10.0] * 30,
            "high": [10.2] * 30,
            "low": [9.7] * 30,
        }
        fake["ema_fast"][28] = 9.1
        return rows, fake

    def _bearish_fixture(self):
        rows = [[i, 10.2, 10.3, 9.7, 10.0, 100.0] for i in range(30)]
        fake = {
            "ema_fast": [9.4] * 29 + [9.0],
            "ema_slow": [9.2] * 30,
            "rsi": [40.0] * 30,
            "volume": [130.0] * 30,
            "volume_average": [100.0] * 30,
            "atr": [2.0] * 30,
            "close": [10.0] * 30,
            "high": [10.3] * 30,
            "low": [9.7] * 30,
        }
        fake["ema_fast"][28] = 9.3
        return rows, fake

    def test_requires_20_closed_one_minute_candles(self):
        result = analyze([[i, 100, 101, 99, 100, 10] for i in range(19)])
        self.assertFalse(result["ready"])
        self.assertEqual(result["signal"], "HOLD")
        self.assertEqual(result["execution_mode"], "SHADOW_ONLY")
        self.assertTrue(result["long_only"])

    def test_bullish_signal_builds_stop_target_and_trailing_plan(self):
        rows, fake = self._bullish_fixture()
        with patch("pine_scalping_strategy._indicators", return_value=fake):
            result = analyze(rows)

        self.assertEqual(result["signal"], "BUY")
        self.assertTrue(result["buy_signal"])
        self.assertFalse(result["short_signal"])
        plan = result["plan"]
        self.assertEqual(plan["direction"], "LONG")
        self.assertAlmostEqual(plan["initial_stop"], 9.0)
        self.assertAlmostEqual(plan["take_profit"], 12.0)
        self.assertAlmostEqual(plan["trail_activation_price"], 11.0)
        self.assertAlmostEqual(plan["trail_activation_distance"], 1.0)
        self.assertAlmostEqual(plan["trail_distance"], 0.5)
        self.assertAlmostEqual(plan["reward_risk"], 2.0)
        self.assertTrue(result["parameters"]["trailing_stop"])
        self.assertEqual(result["parameters"]["initial_capital"], 1000.0)
        self.assertEqual(result["parameters"]["position_percent"], 95.0)
        self.assertEqual(result["parameters"]["commission_percent_per_side"], 0.075)
        self.assertEqual(result["execution_mode"], "SHADOW_ONLY")

    def test_bearish_cross_never_opens_a_short(self):
        rows, fake = self._bearish_fixture()
        with patch("pine_scalping_strategy._indicators", return_value=fake):
            result = analyze(rows)
        self.assertEqual(result["signal"], "HOLD")
        self.assertFalse(result["buy_signal"])
        self.assertFalse(result["short_signal"])
        self.assertIsNone(result["plan"])

    def test_volume_must_be_strictly_greater_than_sma_times_1_2(self):
        rows, fake = self._bullish_fixture()
        fake["volume"][-1] = 120.0
        with patch("pine_scalping_strategy._indicators", return_value=fake):
            result = analyze(rows)
        self.assertEqual(result["signal"], "HOLD")

    def test_rsi_boundaries_are_excluded(self):
        for boundary in (50.0, 70.0):
            rows, fake = self._bullish_fixture()
            fake["rsi"][-1] = boundary
            with patch("pine_scalping_strategy._indicators", return_value=fake):
                result = analyze(rows)
            self.assertEqual(result["signal"], "HOLD")

    def test_no_crossover_means_hold(self):
        rows, fake = self._bullish_fixture()
        fake["ema_fast"][-1] = 9.1
        with patch("pine_scalping_strategy._indicators", return_value=fake):
            result = analyze(rows)
        self.assertEqual(result["signal"], "HOLD")


if __name__ == "__main__":
    unittest.main()
