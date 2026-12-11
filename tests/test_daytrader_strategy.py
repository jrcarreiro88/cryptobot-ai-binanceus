import unittest
from daytrader_strategy import ema, rsi, atr, analyze

class StrategyTests(unittest.TestCase):
    def candles(self,n,step=1.0,volume=100.0):
        out=[]
        for i in range(n):
            p=100+i*step
            out.append([i*300000,p,p+1,p-1,p,volume])
        return out

    def test_ema(self):
        self.assertAlmostEqual(ema([1,2,3,4],2),3.5)

    def test_rsi_rising(self):
        self.assertEqual(rsi(list(range(20))),100.0)

    def test_atr_positive(self):
        self.assertGreater(atr(self.candles(30)),0)

    def test_requires_closed_history(self):
        self.assertEqual(analyze(self.candles(20),self.candles(20,step=2))["signal"],"HOLD")

    def test_flat_market_does_not_buy(self):
        flat=[[i*300000,100,101,99,100,100] for i in range(100)]
        self.assertEqual(analyze(flat,flat)["signal"],"HOLD")

if __name__=="__main__":
    unittest.main()
