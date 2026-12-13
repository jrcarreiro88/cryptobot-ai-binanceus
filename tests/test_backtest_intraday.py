import unittest
from unittest.mock import patch

from backtest_intraday import run_backtest, _signal_at


def make_candles():
    rows = []
    for index in range(25):
        open_price = 100.0
        high = 100.2
        low = 99.8
        close = 100.0
        if index == 22:
            high, low, close = 100.8, 99.5, 100.5
        elif index == 23:
            high, low, close = 101.2, 100.5, 101.0
        elif index == 24:
            open_price, high, low, close = 100.5, 100.7, 99.8, 100.2
        rows.append([index * 60_000, open_price, high, low, close, 130.0])
    return rows


def make_indicators():
    rows = make_candles()
    size = len(rows)
    fast = [9.0] * size
    slow = [9.5] * size
    fast[21] = 10.0
    return {
        "ema_fast": fast,
        "ema_slow": slow,
        "rsi": [60.0] * size,
        "volume_average": [100.0] * size,
        "volume": [130.0] * size,
        "atr": [2.0] * size,
        "mid_line": [99.0] * size,
        "close": [float(row[4]) for row in rows],
        "high": [float(row[2]) for row in rows],
        "low": [float(row[3]) for row in rows],
    }


class PineMinuteBacktestTests(unittest.TestCase):
    def test_signal_uses_the_exact_ema_rsi_volume_and_blue_line_rules(self):
        candles = make_candles()
        indicators = make_indicators()
        signal = _signal_at(candles, indicators, 21)
        self.assertIsNotNone(signal)
        self.assertEqual(signal["setup_type"], "EMA_CROSS")
        self.assertAlmostEqual(signal["reference_entry"], 100.0)
        self.assertAlmostEqual(signal["stop"], 99.0)
        self.assertAlmostEqual(signal["target"], 102.0)
        self.assertAlmostEqual(signal["breakeven_trigger"], 101.0)

    def test_breakeven_is_activated_after_trigger_and_exits_at_entry(self):
        candles = make_candles()
        indicators = make_indicators()
        with patch("backtest_intraday._indicators", return_value=indicators):
            result = run_backtest(candles, fee_rate=0.0002, slippage=0.0005)

        self.assertEqual(result["trades"], 1)
        trade = result["trade_log"][0]
        self.assertEqual(trade["exit_reason"], "BREAKEVEN")
        self.assertTrue(trade["breakeven_active"])
        self.assertAlmostEqual(trade["current_stop"], 100.0)
        self.assertGreater(result["fees_usd"], 0)
        self.assertEqual(result["assumptions"]["use_midline_exit"], False)

    def test_stop_wins_when_stop_and_target_are_touched_in_same_candle(self):
        candles = make_candles()
        candles[22][2] = 103.0
        candles[22][3] = 98.0
        indicators = make_indicators()
        indicators["high"][22] = 103.0
        indicators["low"][22] = 98.0
        with patch("backtest_intraday._indicators", return_value=indicators):
            result = run_backtest(candles, fee_rate=0.0002, slippage=0.0005)

        self.assertEqual(result["trades"], 1)
        self.assertEqual(result["trade_log"][0]["exit_reason"], "BOTH_TOUCHED_STOP_FIRST")


if __name__ == "__main__":
    unittest.main()
