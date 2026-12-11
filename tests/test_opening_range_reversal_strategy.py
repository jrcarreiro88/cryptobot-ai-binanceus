import unittest
from datetime import datetime, timedelta, timezone

from opening_range_reversal_strategy import analyze


def ms(dt):
    return int(dt.timestamp() * 1000)


def make_daily(count=60, rising=True):
    end = datetime(2026, 12, 10, tzinfo=timezone.utc)
    rows = []
    for i in range(count):
        close = 90.0 + i * 0.2 if rising else 110.0 - i * 0.2
        rows.append([
            ms(end - timedelta(days=count - 1 - i)),
            close - 0.1,
            close + 5.0,
            close - 5.0,
            close,
            1000.0,
        ])
    return rows


def make_market():
    day = datetime(2026, 12, 11, tzinfo=timezone.utc)
    day_ms = ms(day)
    daily = make_daily(60, rising=True)

    # Range = 4.0, while daily ATR is approximately 10.0; threshold is 2.5.
    opening_15m = [day_ms, 101.0, 104.0, 100.0, 102.0, 100.0]
    next_15m = [day_ms + 15 * 60_000, 102.0, 102.2, 101.5, 101.8, 90.0]
    closed_15m = [opening_15m, next_15m]

    closed_5m = []
    # Pre-session candles make ATR14(5m) available.
    for i in range(30):
        t = day - timedelta(minutes=(30 - i) * 5)
        close = 101.0 + (i % 3) * 0.1
        closed_5m.append([ms(t), close, close + 0.4, close - 0.4, close, 100.0])

    # Following the opening 15m bar, price sweeps beneath its low,
    # then a bullish reversal closes above the previous candle's high.
    closed_5m.extend([
        [day_ms + 15 * 60_000, 101.0, 101.2, 99.0, 99.5, 130.0],
        [day_ms + 20 * 60_000, 99.5, 100.1, 99.3, 99.6, 140.0],
        [day_ms + 25 * 60_000, 99.6, 101.0, 99.4, 100.5, 180.0],
    ])
    return closed_5m, closed_15m, daily


class OpeningRangeReversalTests(unittest.TestCase):
    def test_valid_daily_bias_opening_range_and_5m_reversal(self):
        five, fifteen, daily = make_market()
        result = analyze(five, fifteen, daily)
        self.assertEqual(result["signal"], "BUY")
        self.assertEqual(result["setup_type"], "OPENING_RANGE_REVERSAL")
        self.assertEqual(result["daily_bias"], "LONG")
        self.assertGreaterEqual(result["opening_range"], result["required_range"])
        self.assertLess(result["stop_price"], result["entry_price"])
        self.assertEqual(result["target_price"], result["opening_range_high"])
        self.assertGreaterEqual(result["reward_risk"], 1.5)

    def test_short_daily_bias_is_skipped_for_spot(self):
        five, fifteen, _ = make_market()
        daily = make_daily(60, rising=False)
        result = analyze(five, fifteen, daily)
        self.assertEqual(result["signal"], "HOLD")
        self.assertEqual(result["daily_bias"], "SHORT")
        self.assertIn("venda a descoberto", result["reason"])

    def test_opening_range_must_reach_25_percent_daily_atr(self):
        five, fifteen, daily = make_market()
        day_ms = int(fifteen[0][0])
        fifteen[0] = [day_ms, 101, 101.5, 101.0, 101.2, 100]
        result = analyze(five, fifteen, daily)
        self.assertEqual(result["signal"], "HOLD")
        self.assertIn("25% do ATR", result["reason"])

    def test_no_buy_without_bullish_reversal_close_over_previous_high(self):
        five, fifteen, daily = make_market()
        last = five[-1]
        five[-1] = [last[0], 99.6, 100.0, 99.4, 99.8, 180]
        result = analyze(five, fifteen, daily)
        self.assertEqual(result["signal"], "HOLD")
        self.assertIn("reversão comprador", result["reason"])

    def test_insufficient_daily_history_holds(self):
        five, fifteen, daily = make_market()
        result = analyze(five, fifteen, daily[:30])
        self.assertEqual(result["signal"], "HOLD")
        self.assertIn("SMA50", result["reason"])


if __name__ == "__main__":
    unittest.main()
