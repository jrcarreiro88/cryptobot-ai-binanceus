from __future__ import annotations

import unittest
from unittest.mock import patch

from pr75_family_ab_audit import (
    VARIANTS,
    _backtest_segment,
    _generate_signals,
    _signal_horizon_metrics,
    _windows,
)


def candle(timestamp: int, open_price: float, high: float, low: float, close: float, volume: float = 100.0):
    return [timestamp, open_price, high, low, close, volume]


def blank_indicators(size: int):
    return {
        "atr": [1.0] * size,
        "ema_200": [90.0] * size,
        "rsi": [50.0] * size,
        "bb_lower": [95.0] * size,
        "bb_width": [0.02] * size,
        "adx_14": [20.0] * size,
        "volume_sma_prior20": [100.0] * size,
        "donchian_high_prior20": [99.0] * size,
        "ema20": [102.0] * size,
    }


class SplitTests(unittest.TestCase):
    def test_five_development_windows_and_independent_last_twenty_percent(self):
        windows = _windows(1000)
        self.assertEqual(len(windows), 6)
        self.assertEqual([(w["start_index"], w["end_index"]) for w in windows[:5]],
                         [(0, 160), (160, 320), (320, 480), (480, 640), (640, 800)])
        self.assertEqual((windows[5]["start_index"], windows[5]["end_index"]), (800, 1000))
        self.assertEqual(windows[5]["role"], "INDEPENDENT_FINAL_HOLDOUT")


class EntrySignalTests(unittest.TestCase):
    def test_mean_reversion_requires_prior_oversold_then_current_confirmation(self):
        size = 212
        candles = [candle(i * 3_600_000, 99.0, 101.0, 98.0, 100.0) for i in range(size)]
        indicators = blank_indicators(size)
        indicators["ema_200"][210] = 90.0
        indicators["bb_lower"][209] = 90.0
        indicators["rsi"][209] = 34.0
        indicators["bb_lower"][210] = 95.0
        candles[209][4] = 89.0
        candles[210][1] = 99.0
        candles[210][4] = 100.0
        with patch("pr75_family_ab_audit.guarded_signal_at", return_value=None):
            signals = _generate_signals(candles, indicators)
        self.assertIn(210, signals["MEAN_REV_TREND"])

    def test_mean_reversion_rejects_non_oversold_previous_candle(self):
        size = 212
        candles = [candle(i * 3_600_000, 99.0, 101.0, 98.0, 100.0) for i in range(size)]
        indicators = blank_indicators(size)
        indicators["rsi"][209] = 35.0
        candles[209][4] = 89.0
        with patch("pr75_family_ab_audit.guarded_signal_at", return_value=None):
            signals = _generate_signals(candles, indicators)
        self.assertNotIn(210, signals["MEAN_REV_TREND"])

    def test_squeeze_uses_prior_100_widths_and_prior_volume_and_donchian(self):
        size = 212
        candles = [candle(i * 3_600_000, 99.0, 100.0, 98.0, 99.0) for i in range(size)]
        indicators = blank_indicators(size)
        indicators["bb_width"][109:209] = [0.02] * 100
        indicators["bb_width"][209] = 0.01
        indicators["bb_width"][210] = 0.50  # breakout bar width is deliberately excluded
        indicators["adx_14"][209] = 24.0
        indicators["adx_14"][210] = 25.0
        indicators["volume_sma_prior20"][210] = 100.0
        indicators["donchian_high_prior20"][210] = 99.0
        candles[210][4] = 100.0
        candles[210][5] = 120.0
        with patch("pr75_family_ab_audit.guarded_signal_at", return_value=None):
            signals = _generate_signals(candles, indicators)
        self.assertIn(210, signals["VOL_SQUEEZE_BREAKOUT"])
        self.assertAlmostEqual(signals["VOL_SQUEEZE_BREAKOUT"][210]["prior_100_width_p25"], 0.02)


class ExecutionTests(unittest.TestCase):
    def test_control_same_candle_stop_and_target_resolves_stop_first(self):
        candles = [
            candle(0, 100, 101, 99, 100),
            candle(3_600_000, 100, 103, 98, 101),
        ]
        signals = {
            "GUARDED": {0: {"atr": 1.0}},
            "MEAN_REV_TREND": {},
            "VOL_SQUEEZE_BREAKOUT": {},
        }
        trades = _backtest_segment(
            candles, {"ema20": [102.0, 102.0]}, signals,
            "GUARDED_CTRL", 0, 2, 0
        )
        self.assertEqual(len(trades), 1)
        self.assertEqual(trades[0]["exit_reason"], "STOP_FIRST_SAME_CANDLE")
        self.assertLess(trades[0]["net_pnl_usd"], 0)

    def test_squeeze_trailing_stop_updated_at_close_applies_next_candle(self):
        candles = [
            candle(0, 100, 101, 99, 100),
            candle(3_600_000, 100, 104, 99, 103),
            candle(7_200_000, 103, 104, 101, 102),
        ]
        signals = {
            "GUARDED": {},
            "MEAN_REV_TREND": {},
            "VOL_SQUEEZE_BREAKOUT": {0: {"atr": 1.0}},
        }
        trades = _backtest_segment(
            candles, {"ema20": [102.0] * 3}, signals,
            "VOL_SQUEEZE_B", 0, 3, 0
        )
        self.assertEqual(len(trades), 1)
        self.assertEqual(trades[0]["exit_reason"], "STOP_TOUCH")
        self.assertAlmostEqual(trades[0]["exit_raw_price"], 102.0)

    def test_mean_reversion_ema20_touch_exits_at_next_open_not_same_candle(self):
        candles = [
            candle(0, 100, 101, 99, 100),
            candle(3_600_000, 100, 103, 99, 102),
            candle(7_200_000, 101, 102, 100, 101),
        ]
        signals = {
            "GUARDED": {},
            "MEAN_REV_TREND": {0: {"atr": 1.0}},
            "VOL_SQUEEZE_BREAKOUT": {},
        }
        indicators = {"ema20": [102.0, 102.0, 102.0]}
        trades = _backtest_segment(
            candles, indicators, signals, "MEAN_REV_A1", 0, 3, 0
        )
        self.assertEqual(len(trades), 1)
        self.assertEqual(trades[0]["exit_reason"], "EMA20_SIGNAL_NEXT_OPEN")
        self.assertEqual(trades[0]["exit_raw_price"], 101.0)
        self.assertEqual(trades[0]["bars_held"], 2)


class TelemetryTests(unittest.TestCase):
    def test_horizon_metrics_truncate_instead_of_imputing(self):
        post = [candle(0, 100, 101, 99, 100), candle(1, 100, 102, 98, 101)]
        self.assertIsNone(_signal_horizon_metrics(post, 100.05, 1.0, 3))


if __name__ == "__main__":
    unittest.main()
