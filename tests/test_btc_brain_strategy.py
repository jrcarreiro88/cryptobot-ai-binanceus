import math
import random
import unittest

from btc_brain_strategy import analyze, ema_array, rsi_wilder, sma_array


class IndicatorTests(unittest.TestCase):
    def test_ema_matches_adjust_false_recursive_average(self):
        result = ema_array([1.0, 2.0, 3.0, 4.0], 2)
        self.assertTrue(math.isnan(result[0]))
        self.assertAlmostEqual(result[1], 1.6666666667)
        self.assertAlmostEqual(result[2], 2.5555555556)

    def test_flat_market_rsi_is_neutral_after_warmup(self):
        result = rsi_wilder([100.0] * 30, 14)
        self.assertTrue(all(math.isnan(x) for x in result[:14]))
        self.assertTrue(all(abs(x - 50.0) < 1e-9 for x in result[14:]))

    def test_sma_requires_a_full_window(self):
        result = sma_array([2.0, 4.0, 6.0, 8.0], 3)
        self.assertTrue(math.isnan(result[0]))
        self.assertTrue(math.isnan(result[1]))
        self.assertAlmostEqual(result[2], 4.0)
        self.assertAlmostEqual(result[3], 6.0)


class PineSignalTests(unittest.TestCase):
    @staticmethod
    def rising_candles(count=240):
        rows, price = [], 100.0
        for i in range(count):
            price += 0.20
            rows.append([i * 3600000, price - 0.05, price + 0.20, price - 0.20, price, 100.0])
        return rows

    def test_insufficient_history_holds(self):
        result = analyze(self.rising_candles(100))
        self.assertFalse(result["ready"])
        self.assertEqual(result["signal"], "HOLD")

    def test_default_parameters_match_user_pine_script(self):
        result = analyze(self.rising_candles())
        self.assertEqual(result["parameters"], {
            "fast_ema": 9, "slow_ema": 21, "trend_ema": 200,
            "rsi_period": 14, "volume_window": 20, "volume_multiplier": 1.2,
        })

    def test_completed_candle_buy_requires_every_pine_filter(self):
        random.seed(4)
        price, rows = 100.0, []
        for i in range(217):
            price += 0.01 + random.gauss(0, 0.6)
            volume = 250.0 if i == 216 else 100.0
            rows.append([i * 3600000, price - 0.1, price + 0.5, price - 0.5, price, volume])
        result = analyze(rows)
        self.assertEqual(result["signal"], "BUY")
        self.assertTrue(result["cross_up"])
        self.assertTrue(result["uptrend"])
        self.assertTrue(50.0 < result["rsi"] < 70.0)
        self.assertTrue(result["high_volume"])

    def test_duplicate_or_out_of_order_candles_are_rejected(self):
        rows = self.rising_candles()
        rows[-1][0] = rows[-2][0]
        with self.assertRaisesRegex(ValueError, "chronological"):
            analyze(rows)

    def test_spot_module_never_emits_a_short_entry(self):
        result = analyze(self.rising_candles())
        self.assertNotEqual(result["signal"], "SHORT")


if __name__ == "__main__":
    unittest.main()
