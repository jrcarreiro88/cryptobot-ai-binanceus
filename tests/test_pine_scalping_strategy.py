import unittest
from unittest.mock import patch

from pine_scalping_strategy import analyze, update_short_trailing


class PineShortOnlyScalpingTests(unittest.TestCase):
    def test_requires_closed_one_minute_history(self):
        result = analyze([[i, 100, 101, 99, 100, 10] for i in range(119)])
        self.assertFalse(result["ready"])
        self.assertEqual(result["signal"], "HOLD")
        self.assertEqual(result["execution_mode"], "SHADOW_ONLY")
        self.assertTrue(result["short_only"])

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
        fake["ema_fast"][118] = 9.1
        return rows, fake

    def test_short_requires_all_bearish_pine_filters(self):
        rows, fake = self._bearish_fixture()
        with patch("pine_scalping_strategy._indicators", return_value=fake):
            result = analyze(rows)
        self.assertTrue(result["short_signal"])
        self.assertEqual(result["signal"], "SHORT")
        self.assertAlmostEqual(result["plan"]["initial_stop"], 13.6)
        self.assertAlmostEqual(result["plan"]["take_profit"], 6.0)
        self.assertAlmostEqual(result["plan"]["trail_activation_price"], 8.4)
        self.assertAlmostEqual(result["plan"]["breakeven_plus_fee_stop"], 9.995)
        self.assertAlmostEqual(result["plan"]["reward_risk"], 2.0 / 1.8)
        self.assertTrue(result["short_only"])
        self.assertEqual(result["execution_mode"], "SHADOW_ONLY")

    def test_no_long_signal_is_emitted(self):
        rows, fake = self._bearish_fixture()
        fake["ema_fast"] = [9.0] * 119 + [9.4]
        fake["ema_slow"] = [9.2] * 120
        fake["ema_fast"][118] = 9.1
        fake["ema_trend"] = [8.5] * 120
        fake["rsi"] = [60.0] * 120
        with patch("pine_scalping_strategy._indicators", return_value=fake):
            result = analyze(rows)
        self.assertFalse(result["short_signal"])
        self.assertEqual(result["signal"], "HOLD")
        self.assertTrue(result["short_only"])

    def test_volume_or_adx_failure_blocks_short(self):
        rows, fake = self._bearish_fixture()
        fake["volume"][-1] = 129.0
        with patch("pine_scalping_strategy._indicators", return_value=fake):
            result = analyze(rows)
        self.assertEqual(result["signal"], "HOLD")
        self.assertFalse(result["short_signal"])

        _, fake = self._bearish_fixture()
        fake["adx"][-1] = 20.0
        with patch("pine_scalping_strategy._indicators", return_value=fake):
            result = analyze(rows)
        self.assertEqual(result["signal"], "HOLD")

    def test_short_trailing_activates_at_40_percent_target_and_locks_005_percent(self):
        updated = update_short_trailing(
            {
                "reference_entry": 100.0,
                "stop": 120.0,
                "take_profit": 80.0,
                "lowest_price": 100.0,
                "trailing_active": False,
            },
            [1, 94, 95, 92, 93, 12],
        )
        self.assertTrue(updated["trailing_active"])
        self.assertAlmostEqual(updated["stop"], 99.95)
        self.assertAlmostEqual(updated["lowest_price"], 92.0)

    def test_short_trailing_stop_never_moves_back_up(self):
        position = {
            "reference_entry": 100.0,
            "stop": 95.0,
            "take_profit": 80.0,
            "lowest_price": 88.0,
            "trailing_active": True,
        }
        updated = update_short_trailing(position, [2, 91, 93, 90, 92, 10])
        self.assertLessEqual(updated["stop"], 95.0)
        self.assertAlmostEqual(updated["stop"], 95.0)


if __name__ == "__main__":
    unittest.main()
