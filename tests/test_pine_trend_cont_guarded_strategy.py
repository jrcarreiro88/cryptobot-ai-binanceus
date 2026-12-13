import unittest
from pine_trend_cont_guarded_strategy import STRATEGY_ID, signal_at

def fixture():
    candles=[[i*60_000,100.0,100.8,99.8,100.3,100.0] for i in range(31)]
    candles[-2]=[29*60_000,100.0,100.5,100.45,100.5,100.0]
    candles[-1]=[30*60_000,100.4,101.2,100.3,101.0,106.0]
    indicators={
        "ema_fast":[100.0]*31,"ema_slow":[100.2]*31,"rsi":[60.0]*31,
        "volume":[100.0]*31,"volume_average":[100.0]*31,"atr":[2.0]*31,
        "mid_line":[100.2]*31,"close":[100.3]*31,
    }
    indicators["ema_fast"][-2:]=[100.5,100.7]
    indicators["ema_slow"][-2:]=[100.3,100.4]
    indicators["close"][-2:]=[100.5,101.0]
    indicators["volume"][-1]=106.0
    return candles,indicators

class GuardedContinuationTests(unittest.TestCase):
    def test_valid_signal_passes_all_three_guards(self):
        candles,indicators=fixture()
        result=signal_at(candles,indicators,30)
        self.assertIsNotNone(result)
        self.assertEqual(result["strategy"],STRATEGY_ID)
        self.assertTrue(result["diagnostics"]["floor_intact"])
        self.assertTrue(result["diagnostics"]["structure_intact"])
        self.assertTrue(result["diagnostics"]["volatility_controlled"])

    def test_rejects_broken_floor(self):
        candles,indicators=fixture()
        candles[-2][3]=99.0
        self.assertIsNone(signal_at(candles,indicators,30))

    def test_rejects_close_below_either_structure_line(self):
        for key,value in (("ema_slow",100.6),("mid_line",100.6)):
            candles,indicators=fixture()
            indicators[key][-1]=value
            self.assertIsNone(signal_at(candles,indicators,30))

    def test_rejects_excessive_previous_candle_range(self):
        candles,indicators=fixture()
        candles[-2][2]=104.0
        self.assertIsNone(signal_at(candles,indicators,30))

if __name__=="__main__":
    unittest.main()
