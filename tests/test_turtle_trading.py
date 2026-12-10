import unittest
from turtle_trading import evaluate


def rows_with_breakout():
    rows = []
    base = 1_700_000_000_000
    for i in range(25):
        close = 100.0 + (i % 2) * 0.2
        rows.append([base + i * 60_000, close, close + 0.5, close - 0.5, close, 10])
    rows.append([base + 25 * 60_000, 100.5, 103.0, 100.0, 102.5, 20])
    return rows


class TurtleTests(unittest.TestCase):
    def test_waits_for_warmup(self):
        self.assertFalse(evaluate(rows_with_breakout()[:10])["ready"])

    def test_buy_on_close_above_prior_channel(self):
        result = evaluate(rows_with_breakout())
        self.assertEqual(result["signal"], "BUY")
        self.assertGreater(result["close"], result["prior_entry_high"])
        self.assertGreater(result["atr"], 0)
        self.assertAlmostEqual(result["stop_distance"], 2 * result["atr"])

    def test_rejects_bad_ohlc(self):
        rows = rows_with_breakout()
        rows[-1][2] = rows[-1][1] - 1
        with self.assertRaises(ValueError):
            evaluate(rows)


if __name__ == "__main__":
    unittest.main()
