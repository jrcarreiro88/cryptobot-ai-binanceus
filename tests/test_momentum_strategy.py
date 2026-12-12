import unittest

from momentum_strategy import signal, size_position


def candles(n=220, price=100.0):
    out = []
    for i in range(n):
        p = price + i * 0.5
        out.append([i * 86400000, p - 0.2, p + 1.0, p - 1.0, p, 1000.0])
    return out


class MomentumStrategyTests(unittest.TestCase):
    def test_trending_market_generates_buy(self):
        result = signal(candles())
        self.assertEqual(result["action"], "BUY")
        self.assertGreater(result["momentum_28d"], 0)

    def test_insufficient_history_holds(self):
        self.assertEqual(signal(candles(80))["action"], "HOLD")

    def test_position_respects_all_caps(self):
        size = size_position(50000, 1000, max_order_usd=15, max_risk_usd=0.5, max_exposure_usd=20)
        self.assertLessEqual(size, 15)
        self.assertLessEqual(size * 3 * 1000 / 50000, 0.5)

    def test_invalid_prices_return_zero(self):
        self.assertEqual(size_position(0, 100), 0)
        self.assertEqual(size_position(100, 0), 0)


if __name__ == "__main__":
    unittest.main()
