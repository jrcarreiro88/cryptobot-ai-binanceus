import unittest
from unittest.mock import patch

from pine_scalping_strategy import analyze, update_long_trailing


class PineScalpingStrategyTests(unittest.TestCase):
    def test_requires_closed_one_minute_history(self):
        result = analyze([[i, 100, 101, 99, 100, 10] for i in range(119)])
        self.assertFalse(result["ready"])
        self.assertEqual(result["signal"], "HOLD")
        self.assertEqual(result["execution_mode"], "SHADOW_ONLY")

    def test_buy_requires_all_supplied_pine_filters(self):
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
            "open": [9.8] * 120,
        }
        fake["ema_fast"][118] = 9.1
        with patch("pine_scalping_strategy._indicators", return_value=fake):
            result = analyze(rows)
        self.assertTrue(result["buy_signal"])
        self.assertEqual(result["signal"], "BUY")
        self.assertAlmostEqual(result["plan"]["initial_stop"], 6.4)
        self.assertAlmostEqual(result["plan"]["take_profit"], 12.4)
        self.assertAlmostEqual(result["plan"]["reward_risk"], 1.2 / 1.8)

    def test_sell_is_flagged_but_not_as_spot_short_execution(self):
        rows = [[i, 9.8, 10.2, 9.7, 10.0, 100.0] for i in range(120)]
        fake = {
            "ema_fast": [9.2] * 119 + [9.0],
            "ema_slow": [9.1] * 120,
            "ema_trend": [10.5] * 120,
            "rsi": [40.0] * 120,
            "volume": [140.0] * 120,
            "volume_average": [100.0] * 120,
            "atr": [2.0] * 120,
            "adx": [25.0] * 120,
            "close": [10.0] * 120,
            "high": [10.2] * 120,
            "low": [9.7] * 120,
            "open": [9.8] * 120,
        }
        fake["ema_fast"][118] = 9.0
        fake["ema_slow"][118] = 9.1
        with patch("pine_scalping_strategy._indicators", return_value=fake):
            result = analyze(rows)
        self.assertTrue(result["sell_signal"])
        self.assertEqual(result["signal"], "SELL_SHORT_UNAVAILABLE_SPOT")
        self.assertFalse(result["spot_short_supported"])

    def test_trailing_activates_at_half_target_and_locks_fee_buffer(self):
        updated = update_long_trailing(
            {
                "reference_entry": 100.0,
                "stop": 80.0,
                "take_profit": 120.0,
                "highest_price": 100.0,
                "trailing_active": False,
            },
            [1, 100, 110, 99, 108, 12],
        )
        self.assertTrue(updated["trailing_active"])
        self.assertAlmostEqual(updated["stop"], 100.1)
        self.assertAlmostEqual(updated["highest_price"], 110.0)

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
