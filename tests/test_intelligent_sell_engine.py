import unittest

from intelligent_sell_engine import evaluate_sell_intelligence


def candle(open_, high, low, close, volume=100):
    return {"open": open_, "high": high, "low": low, "close": close, "volume": volume}


class IntelligentSellEngineTests(unittest.TestCase):
    def test_invalid_or_zero_free_btc_fails_closed(self):
        rows = [candle(10, 11, 9, 10) for _ in range(12)]
        for inventory in (0, -1, float("nan"), "bad"):
            result = evaluate_sell_intelligence(rows, free_btc=inventory)
            self.assertEqual(result["action"], "HOLD")
            self.assertEqual(result["sellable_btc"], 0.0)

    def test_sell_only_uses_free_btc_and_never_short(self):
        rows = [candle(10, 11, 9, 10) for _ in range(12)]
        rows[-2] = candle(10, 11, 9.5, 10.8)
        rows[-1] = candle(10.9, 11, 9.0, 9.4, volume=300)
        result = evaluate_sell_intelligence(rows, free_btc=0.00125)
        self.assertEqual(result["action"], "SELL")
        self.assertEqual(result["sellable_btc"], 0.00125)
        self.assertFalse(result["short_allowed"])
        self.assertFalse(result["execution_allowed"])

    def test_no_inventory_never_creates_sell_or_short(self):
        rows = [candle(10, 11, 9, 10) for _ in range(12)]
        result = evaluate_sell_intelligence(rows, free_btc=0)
        self.assertEqual(result["action"], "HOLD")
        self.assertEqual(result["sellable_btc"], 0.0)

    def test_weak_market_evidence_stays_hold(self):
        rows = [candle(10, 11, 9, 10) for _ in range(12)]
        result = evaluate_sell_intelligence(rows, free_btc=0.01)
        self.assertEqual(result["action"], "HOLD")
        self.assertFalse(result["execution_allowed"])

    def test_invalid_cost_configuration_fails_closed(self):
        rows = [candle(10, 11, 9, 10) for _ in range(12)]
        result = evaluate_sell_intelligence(rows, free_btc=0.01, fee_rate_per_side=-0.1)
        self.assertEqual(result["action"], "HOLD")
        self.assertEqual(result["reason"], "invalid_configuration")


if __name__ == "__main__":
    unittest.main()
