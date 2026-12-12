import unittest
import numpy as np
from ml_brain import build_dataset,chronological_split,train_model,predict_candidate

def candles(n=1200):
    rows=[]; price=30000.0
    for i in range(n):
        change=0.0008*np.sin(i/13.0)+0.0003*np.cos(i/31.0); price*=1.0+change
        rows.append([i*300000,price*(1-0.0002),price*(1+0.001),price*(1-0.001),price,100+(i%17)*3])
    return rows

class MLBrainTests(unittest.TestCase):
    def test_dataset_shapes_and_cost_adjusted_labels(self):
        x,y,ts=build_dataset(candles(),horizon=8,fee_per_side=0.0002,slippage_per_side=0.0005)
        self.assertEqual(x.shape[1],16); self.assertEqual(len(x),len(y)); self.assertEqual(len(y),len(ts)); self.assertTrue(set(np.unique(y)).issubset({0,1})); self.assertEqual(ts[0],36*300000)
    def test_chronological_split_is_ordered_and_purged(self):
        split=chronological_split(1000,embargo=12); self.assertLess(split["train"][-1],split["validation"][0]); self.assertLess(split["validation"][-1],split["test"][0]); self.assertGreater(split["validation"][0]-split["train"][-1],12)

    def test_dataset_purges_windows_crossing_missing_candles(self):
        rows=candles()
        full=len(build_dataset(rows,horizon=8)[0])
        for row in rows[600:]:
            row[0] += 300000
        gapped=len(build_dataset(rows,horizon=8)[0])
        self.assertLess(gapped,full)
    def test_training_reports_separate_validation_and_test(self):
        report=train_model(candles(),horizon=8)["report"]; self.assertFalse(report["trade_authorized"]); self.assertGreater(report["train"]["samples"],0); self.assertGreater(report["validation"]["samples"],0); self.assertGreater(report["test"]["samples"],0); self.assertIn("roc_auc",report["test"])
    def test_prediction_never_authorizes_execution(self):
        trained=train_model(candles(),horizon=8); pred=predict_candidate(trained["model"],candles()); self.assertIn(pred["decision"],{"BUY_CANDIDATE","HOLD"}); self.assertFalse(pred["trade_authorized"])

if __name__=="__main__": unittest.main()
