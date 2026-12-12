import unittest
from strategy_lab import (EXPECTED_CANDIDATES, generate_candidates,
                          run_strategy_lab)


def market(n=3000):
    rows = []
    p = 30000.0
    for i in range(n):
        drift = 0.00012 if (i//180)%2 == 0 else -0.00008
        wave = 0.0005*((i%31)-15)/15
        p *= 1+drift+wave
        rows.append([i*300000, p*(1-0.0001), p*(1+0.001),
                     p*(1-0.001), p, 100+(i%11)*4])
    return rows


class StrategyLabTests(unittest.TestCase):
    def test_grid_has_at_least_two_thousand_unique_candidates(self):
        candidates = generate_candidates()
        keys = {(x["family"], x["lookback"], x["threshold"], x["horizon"])
                for x in candidates}
        self.assertEqual(EXPECTED_CANDIDATES, 2240)
        self.assertEqual(len(candidates), 2240)
        self.assertEqual(len(keys), 2240)

    def test_lab_runs_expanded_grid_with_costs_and_execution_disabled(self):
        result = run_strategy_lab(market(), fee_per_side=0.0002,
                                  slippage_per_side=0.0005, max_candidates=24)
        self.assertEqual(result["candidate_count"], 24)
        self.assertEqual(result["grid_size"], 2240)
        self.assertEqual(result["costs"]["fee_per_side"], 0.0002)
        self.assertIn("train", result["top_validation"][0]["metrics"])
        self.assertIn("validation", result["top_validation"][0]["metrics"])
        self.assertNotIn("test", result["top_validation"][0]["metrics"])
        self.assertFalse(result["trade_authorized"])

    def test_rejects_too_little_history(self):
        with self.assertRaises(ValueError):
            run_strategy_lab(market(100))


if __name__ == "__main__":
    unittest.main()
