import unittest
from unittest.mock import patch

from pine_scalping_strategy import analyze, update_long_trailing


class PineLongOnlyScalpingTests(unittest.TestCase):
    def test_requires_closed_one_minute_history(self):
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

    def test_buy_requires_all_long_only_pine_filters(self):
        rows, fake = self._bullish_fixture()
        with patch("pine_scalping_strategy._indicators", return_value=fake):
            result = analyze(rows)
        self.assertTrue(result["buy_signal"])
        self.assertEqual(result["signal"], "BUY")
        self.assertAlmostEqual(result["plan"]["initial_stop"], 6.4)
        self.assertAlmostEqual(result["plan"]["take_profit"], 14.0)
        self.assertAlmostEqual(result["plan"]["trail_activation_price"], 11.6)
        self.assertAlmostEqual(result["plan"]["breakeven_plus_fee_stop"], 10.005)
        self.assertAlmostEqual(result["plan"]["reward_risk"], 2.0 / 1.8)
        self.assertTrue(result["long_only"])
        self.assertEqual(result["execution_mode"], "SHADOW_ONLY")

    def test_no_short_signal_is_emitted(self):
        rows, fake = self._bullish_fixture()
        fake["ema_fast"] = [9.2] * 119 + [9.0]
        fake["ema_slow"] = [9.1] * 120
        fake["ema_slow"][118] = 9.1
        fake["ema_fast"][118] = 9.0
        fake["ema_trend"] = [10.5] * 120
        fake["rsi"] = [40.0] * 120
        with patch("pine_scalping_strategy._indicators", return_value=fake):
            result = analyze(rows)
        self.assertFalse(result["buy_signal"])
        self.assertEqual(result["signal"], "HOLD")
        self.assertTrue(result["long_only"])

    def test_volume_or_adx_failure_blocks_buy(self):
        rows, fake = self._bullish_fixture()
        fake["volume"][-1] = 129.0
        with patch("pine_scalping_strategy._indicators", return_value=fake):
            result = analyze(rows)
        self.assertEqual(result["signal"], "HOLD")
        self.assertFalse(result["buy_signal"])

        _, fake = self._bullish_fixture()
        fake["adx"][-1] = 20.0
        with patch("pine_scalping_strategy._indicators", return_value=fake):
            result = analyze(rows)
        self.assertEqual(result["signal"], "HOLD")

    def test_trailing_activates_at_40_percent_target_and_locks_005_percent(self):
        updated = update_long_trailing(
            {
                "reference_entry": 100.0,
                "stop": 80.0,
                "take_profit": 120.0,
                "highest_price": 100.0,
                "trailing_active": False,
            },
            [1, 100, 108, 99, 107, 12],
        )
        self.assertTrue(updated["trailing_active"])
        self.assertAlmostEqual(updated["stop"], 100.05)
        self.assertAlmostEqual(updated["highest_price"], 108.0)

    def test_trailing_stop_never_moves_back_down(self):
        position = {
            "reference_entry": 100.0,
            "stop": 105.0,
            "take_profit": 120.0,
            "highest_price": 110.0,
            "trailing_active": True,
        }
        updated = update_long_trailing(position, [2, 105, 108, 104, 107, 10])
        self.assertGreaterEqual(updated["stop"], 105.0)


if __name__ == "__main__":
    unittest.main()
