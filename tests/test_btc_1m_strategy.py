import unittest

from turtle_only import btc_1m_strategy


def candles(count=300):
    rows = []
    start = 200 * 86_400_000
    for i in range(count):
        close = 50000 + i * 2
        rows.append([
            start + i * 60_000, close - 1, close + 5,
            close - 5, close, 100,
        ])
    return rows


class BTC1MStrategyTests(unittest.TestCase):
    def test_requires_at_least_250_closed_candles(self):
        result = btc_1m_strategy.evaluate(candles(200))
        self.assertFalse(result["ready"])
        self.assertEqual(result["signal"], "WAIT")

    def test_returns_confirmed_signal_state_with_indicator_values(self):
        result = btc_1m_strategy.evaluate(candles())
        self.assertTrue(result["ready"])
        self.assertTrue(result["confirmed"])
        self.assertIn(result["signal"], {"BUY", "SELL", "WAIT"})
        for key in ("ema9", "ema21", "ema200", "vwap_utc", "adx", "atr", "atr_sma20", "rsi9"):
            self.assertIn(key, result)
            self.assertIsInstance(result[key], float)

    def test_net_take_profit_price_accounts_for_entry_and_exit_fees(self):
        from turtle_only import btc_1m_worker
        position = {"qty": 0.0001, "cost_usd": 5.0, "entry_fee_usd": 0.005}
        target = btc_1m_worker.net_take_profit_price(position, 0.001, 0.02)
        net_proceeds = position["qty"] * target * (1.0 - 0.001)
        self.assertAlmostEqual(net_proceeds - 5.005, 5.005 * 0.02, places=8)

    def test_rejects_duplicate_candle_timestamps(self):
        rows = candles()
        rows[-1] = list(rows[-2])
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            btc_1m_strategy.evaluate(rows)

    def test_rejects_non_finite_ohlcv(self):
        rows = candles()
        rows[-1][5] = float("nan")
        with self.assertRaisesRegex(ValueError, "Non-finite"):
            btc_1m_strategy.evaluate(rows)


if __name__ == "__main__":
    unittest.main()
