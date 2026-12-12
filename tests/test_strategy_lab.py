import unittest
from strategy_lab import run_strategy_lab

def market(n=1400):
    rows=[]; p=30000.0
    for i in range(n):
        drift=0.00012 if (i//180)%2==0 else -0.00008
        wave=0.0005*((i%31)-15)/15
        p*=1+drift+wave
        rows.append([i*300000,p*(1-0.0001),p*(1+0.001),p*(1-0.001),p,100+(i%11)*4])
    return rows

class StrategyLabTests(unittest.TestCase):
    def test_grid_runs_costs_and_keeps_execution_disabled(self):
        result=run_strategy_lab(market(),fee_per_side=0.0002,slippage_per_side=0.0005,horizon=8,min_validation_trades=5)
        self.assertEqual(result["candidate_count"],36)
        self.assertEqual(result["costs"]["fee_per_side"],0.0002)
        self.assertIn("validation",result["top_validation"][0]["metrics"])\n        self.assertNotIn("test",result["top_validation"][0]["metrics"])\n        if result["selected"] is not None: self.assertIn("test",result["selected"]["metrics"])
        self.assertFalse(result["trade_authorized"])
    def test_rejects_too_little_history(self):
        with self.assertRaises(ValueError): run_strategy_lab(market(100))

if __name__=="__main__": unittest.main()
