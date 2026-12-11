import unittest
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from fair_pricing_strategy import analyze

NY = ZoneInfo("America/New_York")


def sample_1m(last_open):
    """800 closed 1m candles ending at last_open."""
    start = last_open - timedelta(minutes=799)
    candles = []
    for i in range(800):
        t = start + timedelta(minutes=i)
        close = 110.0 - i * 0.01
        candles.append([
            int(t.timestamp() * 1000),
            close + 0.005,
            close + 0.035,
            close - 0.035,
            close,
            100.0,
        ])

    # 09:30 New York fair-price anchor is index 795 when last candle is 09:34.
    anchor = 795
    candles[anchor] = [
        candles[anchor][0], 102.055, 102.09, 102.02, 102.05, 200.0
    ]
    # Move away from fair value, then print a bullish displacement.
    candles[796] = [candles[796][0], 101.40, 101.45, 101.15, 101.20, 150.0]
    candles[797] = [candles[797][0], 101.20, 101.22, 100.92, 100.95, 150.0]
    candles[798] = [candles[798][0], 100.95, 100.98, 100.88, 100.90, 150.0]
    candles[799] = [candles[799][0], 100.90, 101.20, 100.88, 101.15, 220.0]
    return candles


class FairPricingTests(unittest.TestCase):
    def test_spot_long_reversion_displacement(self):
        last_open = datetime(2026, 12, 11, 9, 34, tzinfo=NY)
        one_min = sample_1m(last_open)
        five_min = [[i * 300000, 1, 2, 0.5, 1, 10] for i in range(60)]
        result = analyze(one_min, five_min)

        self.assertEqual(result["signal"], "BUY")
        self.assertEqual(result["setup_type"], "REVERSION_DISPLACEMENT")
        self.assertGreater(result["fair_price"], result["entry_price"])
        self.assertLess(result["stop_price"], result["entry_price"])
        self.assertGreater(result["target_price"], result["entry_price"])
        self.assertGreaterEqual(result["reward_risk"], 1.5)
        self.assertEqual(result["session_name"], "NEW_YORK_OPEN")

    def test_no_entry_outside_session_window(self):
        last_open = datetime(2026, 12, 11, 11, 15, tzinfo=NY)
        one_min = sample_1m(last_open)
        five_min = [[i * 300000, 1, 2, 0.5, 1, 10] for i in range(60)]
        result = analyze(one_min, five_min)
        self.assertEqual(result["signal"], "HOLD")
        self.assertIn("Fora das janelas", result["reason"])

    def test_insufficient_12_hour_history_holds(self):
        one_min = sample_1m(datetime(2026, 12, 11, 9, 34, tzinfo=NY))[100:]
        five_min = [[i * 300000, 1, 2, 0.5, 1, 10] for i in range(60)]
        result = analyze(one_min, five_min)
        self.assertEqual(result["signal"], "HOLD")
        self.assertIn("12 horas", result["reason"])


if __name__ == "__main__":
    unittest.main()
