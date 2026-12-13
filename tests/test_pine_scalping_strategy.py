import unittest
from unittest.mock import patch

from pine_scalping_strategy import analyze


class BlueMidlineSpotScalpingTests(unittest.TestCase):
    def _fixture(self):
        rows = [[i, 9.8, 10.2, 9.7, 10.0, 100.0] for i in range(30)]
        fake = {
            "ema_fast": [9.0] * 30,
            "ema_slow": [9.2] * 30,
            "rsi": [60.0] * 30,
            "volume": [130.0] * 30,
            "volume_average": [100.0] * 30,
            "atr": [2.0] * 30,
            "close": [10.0] * 30,
            "high": [10.2] * 30,
            "low": [9.7] * 30,
            "mid_high": [11.0] * 30,
            "mid_low": [7.0] * 30,
            "mid_line": [9.0] * 30,
        }
        return rows, fake

    def test_requires_sufficient_closed_one_minute_history(self):
        result = analyze([[i, 100, 101, 99, 100, 10] for i in range(21)])
        self.assertFalse(result["ready"])
        self.assertEqual(result["signal"], "HOLD")
        self.assertEqual(result["execution_mode"], "SHADOW_ONLY")

    def test_ema_bullish_cross_above_midline_creates_long_plan(self):
        rows, fake = self._fixture()
        fake["ema_fast"][-2] = 9.1
        fake["ema_fast"][-1] = 9.4
        fake["close"][-1] = 10.0
        with patch("pine_scalping_strategy._indicators", return_value=fake):
            result = analyze(rows)

        self.assertEqual(result["signal"], "BUY")
        self.assertTrue(result["buy_signal"])
        plan = result["plan"]
        self.assertEqual(plan["direction"], "LONG")
        self.assertAlmostEqual(plan["initial_stop"], 9.0)
        self.assertAlmostEqual(plan["take_profit"], 12.0)
        self.assertAlmostEqual(plan["breakeven_trigger_price"], 11.0)
        self.assertAlmostEqual(plan["mid_line"], 9.0)
        self.assertAlmostEqual(plan["reward_risk"], 2.0)
        self.assertEqual(result["parameters"]["initial_capital"], 20.0)
        self.assertEqual(result["parameters"]["position_percent"], 95.0)
        self.assertEqual(result["parameters"]["commission_percent_per_side"], 0.02)
        self.assertFalse(result["spot_short_supported"])

    def test_crossing_above_blue_midline_with_ema_alignment_creates_long(self):
        rows, fake = self._fixture()
        fake["ema_fast"][-1] = 9.4
        fake["ema_slow"][-1] = 9.2
        fake["ema_fast"][-2] = 9.4
        fake["ema_slow"][-2] = 9.2
        fake["close"][-2] = 8.8
        fake["close"][-1] = 10.0
        fake["mid_line"][-2] = 9.0
        fake["mid_line"][-1] = 9.0
        with patch("pine_scalping_strategy._indicators", return_value=fake):
            result = analyze(rows)
        self.assertEqual(result["signal"], "BUY")
        self.assertTrue(result["mid_cross"])
        self.assertFalse(result["ema_cross"])

    def test_midline_exit_is_disabled_and_breakeven_trigger_is_detected(self):
        rows, fake = self._fixture()
        fake["close"][-2] = 9.2
        fake["close"][-1] = 8.8
        fake["mid_line"][-2] = 9.0
        fake["mid_line"][-1] = 9.0
        fake["high"][-1] = 11.1
        position = {"entry": 10.0, "breakeven_trigger_price": 11.0}
        with patch("pine_scalping_strategy._indicators", return_value=fake):
            result = analyze(rows, position=position)
        self.assertEqual(result["signal"], "IN_POSITION")
        self.assertIsNone(result["exit_signal"])
        self.assertTrue(result["midline_crossunder"])
        self.assertTrue(result["breakeven_triggered"])
        self.assertFalse(result["parameters"]["use_midline_exit"])

    def test_no_new_entry_while_position_is_open(self):
        rows, fake = self._fixture()
        fake["ema_fast"][-2] = 9.1
        fake["ema_fast"][-1] = 9.4
        position = {"entry": 10.0, "breakeven_trigger_price": 11.0}
        with patch("pine_scalping_strategy._indicators", return_value=fake):
            result = analyze(rows, position=position)
        self.assertFalse(result["buy_signal"])
        self.assertEqual(result["signal"], "IN_POSITION")

    def test_volume_filter_must_be_strictly_greater_than_1_2(self):
        rows, fake = self._fixture()
        fake["ema_fast"][-2] = 9.1
        fake["ema_fast"][-1] = 9.4
        fake["volume"][-1] = 120.0
        with patch("pine_scalping_strategy._indicators", return_value=fake):
            result = analyze(rows)
        self.assertEqual(result["signal"], "HOLD")

    def test_rsi_boundaries_are_excluded(self):
        for boundary in (50.0, 70.0):
            rows, fake = self._fixture()
            fake["ema_fast"][-2] = 9.1
            fake["ema_fast"][-1] = 9.4
            fake["rsi"][-1] = boundary
            with patch("pine_scalping_strategy._indicators", return_value=fake):
                result = analyze(rows)
            self.assertEqual(result["signal"], "HOLD")


if __name__ == "__main__":
    unittest.main()
