import unittest
from strategy_brain import analyze_strategy_brain, STRATEGY_LIBRARY


def candles(closes, volume=100.0):
    return [[i * 300000, x, x + .2, x - .2, x, volume] for i, x in enumerate(closes)]


class StrategyBrainTests(unittest.TestCase):
    def test_strategy_library_records_candle_knowledge(self):
        self.assertIn("bullish_engulfing", STRATEGY_LIBRARY["candlestick"])
        self.assertIn("momentum", STRATEGY_LIBRARY)

    def test_insufficient_history_holds(self):
        result = analyze_strategy_brain(candles([100 + i for i in range(20)]), [], [])
        self.assertEqual(result["decision"], "HOLD")

    def test_aligned_uptrend_is_buy_candidate(self):
        up = candles([100 + i * .2 + 1.1 * __import__('math').sin(i * __import__('math').pi / 4) for i in range(90)])
        result = analyze_strategy_brain(up, up, up)
        self.assertEqual(result["decision"], "BUY")
        self.assertFalse(result["confidence_is_calibrated"])
        self.assertGreater(result["bullish_points"], result["bearish_points"])

    def test_aligned_downtrend_is_sell_or_hold_not_buy(self):
        down = candles([120 - i * .2 for i in range(90)])
        result = analyze_strategy_brain(down, down, down)
        self.assertIn(result["decision"], ("SELL", "HOLD"))
        self.assertNotEqual(result["decision"], "BUY")

    def test_extreme_volatility_blocks(self):
        closes = [100 + (2 if i % 2 else -2) for i in range(90)]
        rows = candles(closes)
        result = analyze_strategy_brain(rows, rows, rows)
        self.assertEqual(result["decision"], "HOLD")
        self.assertIn("Volatilidade extrema", result["reason"])


if __name__ == "__main__":
    unittest.main()
