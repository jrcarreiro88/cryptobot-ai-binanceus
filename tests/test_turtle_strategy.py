import unittest
from strategy import breakout_levels, true_ranges

class TurtleStrategyTests(unittest.TestCase):
    def candles(self, count=60):
        return [[i * 86400000, 99 + i, 102 + i, 98 + i, 100 + i, 10]
                for i in range(count)]

    def test_channel_levels(self):
        levels = breakout_levels(self.candles())
        self.assertEqual(levels["s1_entry"], 161)
        self.assertEqual(levels["s2_entry"], 161)
        self.assertEqual(levels["s1_exit"], 148)
        self.assertEqual(levels["s2_exit"], 138)

    def test_requires_56_closed_bars(self):
        with self.assertRaises(ValueError):
            breakout_levels(self.candles(55))

    def test_true_range_includes_gaps(self):
        candles = [[0, 10, 12, 9, 11, 1], [1, 15, 16, 14, 15, 1]]
        self.assertEqual(true_ranges(candles), [3, 5])

    def test_n_uses_original_wilder_smoothing(self):
        candles = self.candles()
        ranges = true_ranges(candles)
        expected = sum(ranges[:20]) / 20
        for value in ranges[20:]:
            expected = (19 * expected + value) / 20
        self.assertAlmostEqual(breakout_levels(candles)["n"], expected)

if __name__ == "__main__":
    unittest.main()
