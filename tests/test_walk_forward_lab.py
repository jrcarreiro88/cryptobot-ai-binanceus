import unittest
from walk_forward_lab import run_walk_forward

def candles(n=1600):
    rows=[]; price=50000.0
    for i in range(n):
        drift=0.00015 if (i//80)%2==0 else -0.00012
        op=price; close=price*(1+drift)
        rows.append([i*300000,op,max(op,close)*1.001,min(op,close)*.999,close,10.0+(i%7)])
        price=close
    return rows

class WalkForwardLabTests(unittest.TestCase):
    def test_runs_all_candidates_and_never_authorizes(self):
        r=run_walk_forward(candles())
        self.assertEqual(r["candidate_count"],36)
        self.assertEqual(r["fold_count"],5)
        self.assertFalse(r["trade_authorized"])
        self.assertEqual(len(r["top_validation"]),10)
    def test_insufficient_history_rejected(self):
        with self.assertRaises(ValueError): run_walk_forward(candles(500))
    def test_invalid_folds_rejected(self):
        with self.assertRaises(ValueError): run_walk_forward(candles(),folds=2)

if __name__=="__main__": unittest.main()
