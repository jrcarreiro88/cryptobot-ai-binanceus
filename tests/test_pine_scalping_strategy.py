import unittest
from unittest.mock import patch

from pine_scalping_strategy import analyze


class PineLongShortScalpingTests(unittest.TestCase):
    def test_requires_120_closed_one_minute_candles(self):
        result = analyze([[i, 100, 101, 99, 100, 10] for i in range(119)])
        self.assertFalse(result["ready"])
        self.assertEqual(result["signal"], "HOLD")
        self.assertEqual(result["execution_mode"], "SHADOW_ONLY")

    def _bullish_fixture(self):
        rows = [[i, 9.8, 10.2, 9.7, 10.0, 100.0] for i in range(120)]
        fake = {
            "ema_fast": [9.0] * 119 + [9.4],
            "ema_slow": [9.2] * 120,
            "ema_trend": [8.5] * 120,
            "rsi": [60.0] * 120,
            "volume": [140.0] * 120,
            "volume_average": [100.0] * 120,
            "atr": [2.0] * 120,
            "adx": [25.0] * 120,
            "close": [10.0] * 120,
            "high": [10.2] * 120,
            "low": [9.7] * 120,
        }
        fake["ema_fast"][118] = 9.1
        return rows, fake

    def _bearish_fixture(self):
        rows = [[i, 10.2, 10.3, 9.7, 10.0, 100.0] for i in range(120)]
        fake = {
            "ema_fast": [9.4] * 119 + [9.0],
            "ema_slow": [9.2] * 120,
            "ema_trend": [10.5] * 120,
            "rsi": [40.0] * 120,
            "volume": [140.0] * 120,
            "volume_average": [100.0] * 120,
            "atr": [2.0] * 120,
            "adx": [25.0] * 120,
            "close": [10.0] * 120,
            "high": [10.3] * 120,
            "low": [9.7] * 120,
        }
        fake["ema_fast"][118] = 9.3
        return rows, fake

    def test_bullish_signal_and_long_stop_target(self):
        rows, fake = self._bullish_fixture()
        with patch("pine_scalping_strategy._indicators", return_value=fake):
            result = analyze(rows)
        self.assertEqual(result["signal"], "BUY")
        self.assertTrue(result["buy_signal"])
        self.assertAlmostEqual(result["plan"]["initial_stop"], 6.4)
        self.assertAlmostEqual(result["plan"]["take_profit"], 12.4)
        self.assertAlmostEqual(result["plan"]["reward_risk"], 1.2 / 1.8)
        self.assertEqual(result["plan"]["direction"], "LONG")
        self.assertEqual(result["execution_mode"], "SHADOW_ONLY")

    def test_bearish_signal_and_short_stop_target(self):
        rows, fake = self._bearish_fixture()
        with patch("pine_scalping_strategy._indicators", return_value=fake):
            result = analyze(rows)
        self.assertEqual(result["signal"], "SHORT")
        self.assertTrue(result["short_signal"])
        self.assertAlmostEqual(result["plan"]["initial_stop"], 13.6)
        self.assertAlmostEqual(result["plan"]["take_profit"], 7.6)
        self.assertAlmostEqual(result["plan"]["reward_risk"], 1.2 / 1.8)
        self.assertEqual(result["plan"]["direction"], "SHORT")
        self.assertFalse(result["spot_short_supported"])

    def test_long_condition_does_not_emit_short(self):
        rows, fake = self._bullish_fixture()
        with patch("pine_scalping_strategy._indicators", return_value=fake):
            result = analyze(rows)
        self.assertFalse(result["short_signal"])
        self.assertEqual(result["signal"], "BUY")

    def test_volume_and_adx_filters_block_entries(self):
        rows, fake = self._bullish_fixture()
        fake["volume"][-1] = 129.0
        with patch("pine_scalping_strategy._indicators", return_value=fake):
            result = analyze(rows)
        self.assertEqual(result["signal"], "HOLD")

        rows, fake = self._bearish_fixture()
        fake["adx"][-1] = 20.0
        with patch("pine_scalping_strategy._indicators", return_value=fake):
            result = analyze(rows)
        self.assertEqual(result["signal"], "HOLD")


if __name__ == "__main__":
    unittest.main()
