import unittest

from bnf_elastic import evaluate


def candles_with_tail(previous_open, previous_close, current_open, current_close):
    rows = []
    base = 1_765_000_000_000
    # Stable pre-move history creates narrow 20-period Bollinger bands.
    for i in range(25):
        close = 100.0 + (0.08 if i % 2 else -0.08)
        open_ = 100.0
        rows.append([base + i * 60_000, open_, max(open_, close) + 0.05,
                     min(open_, close) - 0.05, close, 100.0])
    rows.append([base + 25 * 60_000, previous_open,
                 max(previous_open, previous_close) + 0.1,
                 min(previous_open, previous_close) - 0.1,
                 previous_close, 180.0])
    rows.append([base + 26 * 60_000, current_open,
                 max(current_open, current_close) + 0.1,
                 min(current_open, current_close) - 0.1,
                 current_close, 160.0])
    return rows


class BnfElasticTests(unittest.TestCase):
    def test_waits_for_enough_closed_candles(self):
        result = evaluate(candles_with_tail(100, 80, 82, 95)[:10])
        self.assertEqual(result["signal"], "WAIT")
        self.assertFalse(result["ready"])

    def test_buy_requires_lower_three_sigma_excursion_then_bullish_reentry(self):
        rows = candles_with_tail(100, 80, 82, 95)
        result = evaluate(rows)
        self.assertEqual(result["signal"], "BUY")
        self.assertTrue(result["outside_lower_previous"])
        self.assertTrue(result["reentered_from_below"])
        self.assertTrue(result["bullish_confirmation"])

    def test_sell_exit_requires_upper_three_sigma_excursion_then_bearish_reentry(self):
        rows = candles_with_tail(100, 120, 118, 105)
        result = evaluate(rows)
        self.assertEqual(result["signal"], "SELL")
        self.assertTrue(result["outside_upper_previous"])
        self.assertTrue(result["reentered_from_above"])
        self.assertTrue(result["bearish_confirmation"])

    def test_no_trade_when_price_does_not_reenter_band(self):
        rows = candles_with_tail(100, 80, 80, 79)
        result = evaluate(rows)
        self.assertEqual(result["signal"], "WAIT")

    def test_rejects_invalid_ohlc(self):
        rows = candles_with_tail(100, 80, 82, 95)
        rows[-1][2] = rows[-1][1] - 1
        with self.assertRaises(ValueError):
            evaluate(rows)


if __name__ == "__main__":
    unittest.main()
