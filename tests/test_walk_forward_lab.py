import unittest
from strategy_lab import EXPECTED_CANDIDATES, generate_candidates
from walk_forward_lab import run_walk_forward


def candles(n=5000):
    rows = []
    price = 50000.0
    for i in range(n):
        drift = 0.00015 if (i//80)%2 == 0 else -0.00012
        op = price
        close = price*(1+drift)
        rows.append([i*300000, op, max(op,close)*1.001,
                     min(op,close)*0.999, close, 10.0+(i%7)])
        price = close
    return rows


class WalkForwardLabTests(unittest.TestCase):
    def test_pre_screens_full_grid_and_never_authorizes(self):
        result = run_walk_forward(candles(), shortlist_size=8)
        self.assertEqual(result["candidate_count"], EXPECTED_CANDIDATES)
        self.assertEqual(result["shortlist_size"], 8)
        self.assertEqual(result["walk_forward_evaluated"], 8)
        self.assertEqual(result["fold_count"], 5)
        self.assertFalse(result["trade_authorized"])

    def test_insufficient_history_rejected(self):
        with self.assertRaises(ValueError):
            run_walk_forward(candles(500))

    def test_invalid_folds_rejected(self):
        with self.assertRaises(ValueError):
            run_walk_forward(candles(), folds=2)


if __name__ == "__main__":
    unittest.main()
