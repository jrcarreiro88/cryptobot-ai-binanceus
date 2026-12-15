import unittest

from intelligent_profit_runner import ProfitRunnerState, evaluate_profit_runner


def candles_from_closes(closes, volumes=None):
    rows = []
    volumes = volumes or [100.0] * len(closes)
    for i, close in enumerate(closes):
        rows.append([i * 3600000, close, close + 1, close - 1, close, volumes[i]])
    return rows


class ProfitRunnerTests(unittest.TestCase):
    def test_insufficient_history_holds(self):
        result = evaluate_profit_runner(candles_from_closes([100 + i for i in range(10)]))
        self.assertEqual(result["decision"], "HOLD")
        self.assertFalse(result["ready"])

    def test_ordinary_pullback_from_high_does_not_sell(self):
        closes = [100 + i for i in range(22)] + [120, 119, 118]
        result = evaluate_profit_runner(candles_from_closes(closes))
        self.assertEqual(result["decision"], "HOLD")

    def test_profit_runner_tracks_highest_close_without_using_it_as_exit(self):
        rows = candles_from_closes([100 + i * 0.5 for i in range(25)])
        state = ProfitRunnerState()
        result = evaluate_profit_runner(rows, state)
        self.assertEqual(result["decision"], "HOLD")
        self.assertEqual(result["highest_close"], rows[-1][4])
        self.assertEqual(state.highest_close, rows[-1][4])

    def test_duplicate_timestamps_rejected(self):
        rows = candles_from_closes([100 + i for i in range(25)])
        rows[-1][0] = rows[-2][0]
        with self.assertRaisesRegex(ValueError, "cronológica"):
            evaluate_profit_runner(rows)

    def test_bearish_breakdown_with_confirmation_sells(self):
        closes = [100 + i * 0.5 for i in range(24)]
        rows = candles_from_closes(closes)
        # Three genuinely bearish candles; the final close breaks prior lows.
        rows += [
            [24 * 3600000, 112.0, 113.0, 109.0, 110.0, 100.0],
            [25 * 3600000, 110.0, 111.0, 107.0, 108.0, 110.0],
            [26 * 3600000, 108.0, 109.0, 102.0, 104.0, 180.0],
        ]
        result = evaluate_profit_runner(rows)
        self.assertEqual(result["decision"], "SELL")
        self.assertTrue(result["signals"]["structure_break"])
        self.assertGreaterEqual(result["bearish_confirmations"], 2)


if __name__ == "__main__":
    unittest.main()
