import unittest

from market_regime_intelligence import classify_market_regime


def series(closes, spread=0.5):
    return [
        {"open": c-0.1, "high": c+spread, "low": c-spread, "close": c, "volume": 100}
        for c in closes
    ]


class MarketRegimeTests(unittest.TestCase):
    def test_insufficient_data_is_unknown_and_fail_closed(self):
        result = classify_market_regime(series([100+i for i in range(10)]))
        self.assertEqual(result["regime"], "UNKNOWN")
        self.assertFalse(result["execution_allowed"])

    def test_uptrend_classifies_buy_research_only(self):
        closes = [100 + i*0.2 for i in range(40)]
        result = classify_market_regime(series(closes))
        self.assertEqual(result["regime"], "TREND_UP")
        self.assertTrue(result["allow_buy_research"])
        self.assertFalse(result["execution_allowed"])

    def test_downtrend_classifies_sell_research_only(self):
        closes = [120 - i*0.2 for i in range(40)]
        result = classify_market_regime(series(closes))
        self.assertEqual(result["regime"], "TREND_DOWN")
        self.assertTrue(result["allow_sell_research"])
        self.assertFalse(result["execution_allowed"])

    def test_flat_market_is_range(self):
        closes = [100 + (0.1 if i % 2 else -0.1) for i in range(40)]
        result = classify_market_regime(series(closes))
        self.assertEqual(result["regime"], "RANGE")
        self.assertFalse(result["allow_buy_research"])
        self.assertFalse(result["allow_sell_research"])

    def test_invalid_candle_fails_closed(self):
        rows = series([100+i*0.1 for i in range(40)])
        rows[-1]["low"] = rows[-1]["high"] + 1
        self.assertEqual(classify_market_regime(rows)["regime"], "UNKNOWN")


if __name__ == "__main__":
    unittest.main()
