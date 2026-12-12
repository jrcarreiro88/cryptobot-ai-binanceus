import unittest
from chart_analysis_brain import analyze_chart

def series(n=260, drift=0.12):
    rows=[]; p=100.0
    for i in range(n):
        p*=1+drift/100+0.001*((i%7)-3)
        rows.append([i*300000,p*.999,p*1.003,p*.997,p,100+(i%9)*10])
    return rows

class ChartBrainTests(unittest.TestCase):
    def test_reports_core_indicators_and_levels(self):
        result=analyze_chart({"5m":series(),"1h":series(260,.08)})
        frame=result["timeframes"]["5m"]
        for key in ("ema","rsi14","macd","bollinger20","atr14","adx14","support_levels","resistance_levels","fibonacci_retracements","vwap_utc_session"):
            self.assertIn(key,frame)
        self.assertFalse(result["trade_authorized"])
        self.assertFalse(result["score_is_probability"])

    def test_rejects_bad_ohlcv(self):
        rows=series(); rows[-1][2]=1
        with self.assertRaises(ValueError): analyze_chart({"5m":rows})

    def test_rejects_duplicate_or_unordered_candles(self):
        rows=series(); rows[-1][0]=rows[-2][0]
        with self.assertRaises(ValueError): analyze_chart({"5m":rows})

    def test_insufficient_history_fails_closed(self):
        with self.assertRaises(ValueError): analyze_chart({"5m":series(30)})

if __name__=="__main__": unittest.main()
