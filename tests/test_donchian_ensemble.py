import unittest
from backtest_donchian_ensemble import update_models, run, LOOKBACKS, contiguous_blocks, coverage_summary

def rising(n=260):
    out=[]
    for i in range(n):
        p=100+i*1.0
        out.append([i*86400000,p,p+2,p-2,p,1000])
    return out

class DonchianTests(unittest.TestCase):
    def test_model_count_and_lookbacks(self):
        self.assertEqual(len(LOOKBACKS),5)
        active,stops=update_models(rising(220),[False]*5,[0.0]*5)
        self.assertEqual(len(active),5)
        self.assertEqual(len(stops),5)
    def test_backtest_respects_capital_and_returns_metrics(self):
        result=run(rising(260))
        self.assertIn("net_pnl_usd",result)
        self.assertLessEqual(result["ending_equity_usd"],1000)
    def test_rejects_insufficient_history(self):
        with self.assertRaises(ValueError):
            run(rising(100))

    def test_oos_accepts_prior_history_for_indicator_warmup(self):
        train = rising(220)
        test = rising(5)
        result = run(test, warmup_candles=train)
        self.assertEqual(result["candles"], 5)
        self.assertIn("net_pnl_usd", result)

    def test_channel_excludes_current_candle(self):
        history = rising(201)
        history[-1][4] = history[-2][4]  # Equal prior close is not a strict breakout.
        active, stops = update_models(history, [False]*5, [0.0]*5)
        self.assertFalse(any(active))

    def test_missing_days_split_history_blocks(self):
        history = rising(10)
        history[6][0] += 10 * 86400000
        blocks = contiguous_blocks(history)
        self.assertEqual(len(blocks), 2)
        report = coverage_summary(history)
        self.assertEqual(report["gaps"][0]["missing_daily_candles"], 10)

if __name__=="__main__":
    unittest.main()
