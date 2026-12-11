import unittest
from strategy import breakout_levels, true_ranges

class TurtleStrategyTests(unittest.TestCase):
    def candles(self, count=60):
        return [[i * 86400000, 99 + i, 102 + i, 98 + i, 100 + i, 10]
                for i in range(count)]

    def test_channel_levels_and_atr(self):
        lv = breakout_levels(self.candles())
        self.assertEqual(lv["s1_entry"], 161)
        self.assertEqual(lv["s2_entry"], 161)
        self.assertEqual(lv["s1_exit"], 148)
        self.assertEqual(lv["s2_exit"], 138)
        self.assertGreater(lv["n"], 0)

    def test_requires_56_closed_bars(self):
        with self.assertRaises(ValueError):
            breakout_levels(self.candles(55))

    def test_true_range_includes_gaps(self):
        candles = [[0, 10, 12, 9, 11, 1], [1, 15, 16, 14, 15, 1]]
        self.assertEqual(true_ranges(candles), [3, 5])

if __name__ == "__main__":
    unittest.main()
