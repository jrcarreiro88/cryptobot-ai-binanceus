import unittest

from market_data import diagnose_ohlcv


class DiagnoseOhlcvTests(unittest.TestCase):
    def candles(self, count=5, interval=60_000, now_ms=1_000_000):
        start = now_ms - (count - 1) * interval
        return [
            [start + i * interval, 100, 101, 99, 100, 0 if i % 2 else 0.01]
            for i in range(count)
        ]

    def test_zero_volume_is_measured_not_rejected(self):
        result = diagnose_ohlcv(self.candles(), "1m", now_ms=1_000_000)
        self.assertTrue(result["valid"])
        self.assertEqual(result["zero_volume_bars"], 2)
        self.assertEqual(result["nonzero_volume_bars"], 3)

    def test_duplicate_timestamp_is_rejected(self):
        rows = self.candles()
        rows[2][0] = rows[1][0]
        result = diagnose_ohlcv(rows, "1m", now_ms=1_000_000)
        self.assertFalse(result["valid"])
        self.assertIn("duplicate_timestamp", result["problems"])

    def test_missing_intervals_are_counted(self):
        rows = self.candles()
        rows[3][0] += 120_000
        rows[4][0] += 120_000
        result = diagnose_ohlcv(rows, "1m", now_ms=1_000_000)
        self.assertEqual(result["missing_intervals"], 2)

    def test_stale_feed_is_rejected(self):
        rows = self.candles(now_ms=1_000_000)
        result = diagnose_ohlcv(rows, "1m", now_ms=1_000_000 + 180_001)
        self.assertFalse(result["valid"])
        self.assertIn("stale_feed", result["problems"])

    def test_invalid_ohlc_is_rejected(self):
        rows = self.candles()
        rows[-1][2] = 90
        result = diagnose_ohlcv(rows, "1m", now_ms=1_000_000)
        self.assertFalse(result["valid"])
        self.assertIn("row_4_invalid_ohlc_range", result["problems"])


if __name__ == "__main__":
    unittest.main()
