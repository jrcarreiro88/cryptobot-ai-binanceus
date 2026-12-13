from __future__ import annotations

import unittest

from pr77_trend_audit import (
    INTERVALS_MS,
    WARMUP_BARS,
    _backtest_period_segment,
    _trade_metrics,
    _windows,
    generate_signals,
)


def candle(index, open_price=100.0, high=101.0, low=99.0, close=100.0):
    return [index * INTERVALS_MS["4h"], open_price, high, low, close, 100.0]


def empty_indicators(size):
    return {
        "ema20": [100.0] * size,
        "ema_50": [101.0] * size,
        "ema_200": [100.0] * size,
        "atr": [1.0] * size,
        "donchian_high_prev20": [102.0] * size,
    }


class SignalTests(unittest.TestCase):
    def test_donchian_breakout_uses_previous_twenty_highs_and_bull_regime(self):
        size = WARMUP_BARS + 2
        candles = [candle(i) for i in range(size)]
        indicators = empty_indicators(size)
        candles[WARMUP_BARS][1] = 102.0
        candles[WARMUP_BARS][4] = 103.0
        indicators["donchian_high_prev20"][WARMUP_BARS] = 102.0
        signals = generate_signals(candles, indicators)
        self.assertIn(WARMUP_BARS, signals["TREND_DONCHIAN"])

    def test_donchian_signal_rejected_when_close_does_not_clear_prior_channel(self):
        size = WARMUP_BARS + 2
        candles = [candle(i) for i in range(size)]
        indicators = empty_indicators(size)
        candles[WARMUP_BARS][4] = 102.0
        indicators["donchian_high_prev20"][WARMUP_BARS] = 102.0
        signals = generate_signals(candles, indicators)
        self.assertNotIn(WARMUP_BARS, signals["TREND_DONCHIAN"])

    def test_pullback_requires_retracement_and_bullish_high_break_confirmation(self):
        size = WARMUP_BARS + 2
        candles = [candle(i) for i in range(size)]
        indicators = empty_indicators(size)
        prev = WARMUP_BARS - 1
        index = WARMUP_BARS
        candles[prev][1] = 101.2
        candles[prev][2] = 102.0
        candles[prev][3] = 100.1
        candles[prev][4] = 100.8  # red candle, still above previous EMA50
        candles[index][1] = 102.0
        candles[index][2] = 104.0
        candles[index][3] = 101.5
        candles[index][4] = 103.0  # bullish and above previous high
        indicators["ema20"][prev] = 100.0
        indicators["ema_50"][prev] = 100.0
        indicators["ema_50"][index] = 100.5
        indicators["ema_200"][index] = 99.0
        signals = generate_signals(candles, indicators)
        self.assertIn(index, signals["TREND_PULLBACK"])

    def test_pullback_does_not_add_an_unlisted_red_candle_body_filter(self):
        size = WARMUP_BARS + 2
        candles = [candle(i) for i in range(size)]
        indicators = empty_indicators(size)
        prev = WARMUP_BARS - 1
        index = WARMUP_BARS
        candles[prev][1] = 100.7
        candles[prev][2] = 102.0
        candles[prev][3] = 100.1
        candles[prev][4] = 100.8  # green candle, low still touches the EMA20 zone
        candles[index][1] = 102.0
        candles[index][2] = 104.0
        candles[index][3] = 101.5
        candles[index][4] = 103.0
        indicators["ema20"][prev] = 100.0
        indicators["ema_50"][prev] = 100.0
        indicators["ema_50"][index] = 100.5
        indicators["ema_200"][index] = 99.0
        signals = generate_signals(candles, indicators)
        self.assertIn(index, signals["TREND_PULLBACK"])

    def test_pullback_rejected_when_previous_close_loses_ema50(self):
        size = WARMUP_BARS + 2
        candles = [candle(i) for i in range(size)]
        indicators = empty_indicators(size)
        prev = WARMUP_BARS - 1
        index = WARMUP_BARS
        candles[prev][1] = 101.0
        candles[prev][3] = 98.0
        candles[prev][4] = 99.0
        candles[index][1] = 100.0
        candles[index][4] = 103.0
        candles[index][2] = 104.0
        indicators["ema20"][prev] = 100.0
        indicators["ema_50"][prev] = 100.0
        indicators["ema_50"][index] = 101.0
        indicators["ema_200"][index] = 99.0
        signals = generate_signals(candles, indicators)
        self.assertNotIn(index, signals["TREND_PULLBACK"])


class ExecutionTests(unittest.TestCase):
    def test_donchian_trailing_stop_update_applies_only_to_next_candle(self):
        candles = [
            candle(0, 100, 101, 99, 100),
            candle(1, 100, 110, 99, 108),
            candle(2, 108, 109, 107, 108),
        ]
        signals = {
            "TREND_DONCHIAN": {0: {"atr": 1.0}},
            "TREND_PULLBACK": {},
        }
        trades = _backtest_period_segment(
            candles, signals, "TREND_DONCHIAN", 0, 3
        )
        self.assertEqual(len(trades), 1)
        self.assertEqual(trades[0]["exit_reason"], "STOP_TOUCH")
        self.assertAlmostEqual(trades[0]["exit_reference_price"], 107.5)

    def test_pullback_same_candle_stop_and_target_resolves_stop_first(self):
        candles = [
            candle(0, 100, 101, 99, 100),
            candle(1, 100, 104, 98, 102),
        ]
        signals = {
            "TREND_DONCHIAN": {},
            "TREND_PULLBACK": {0: {"atr": 1.0}},
        }
        trades = _backtest_period_segment(
            candles, signals, "TREND_PULLBACK", 0, 2
        )
        self.assertEqual(len(trades), 1)
        self.assertEqual(trades[0]["exit_reason"], "STOP_FIRST_SAME_CANDLE")
        self.assertLess(trades[0]["net_pnl_usd"], 0.0)

    def test_open_position_liquidates_at_period_end(self):
        candles = [candle(0), candle(1), candle(2)]
        signals = {
            "TREND_DONCHIAN": {0: {"atr": 1.0}},
            "TREND_PULLBACK": {},
        }
        trades = _backtest_period_segment(
            candles, signals, "TREND_DONCHIAN", 0, 3
        )
        self.assertEqual(len(trades), 1)
        self.assertEqual(
            trades[0]["exit_reason"],
            "PERIOD_OR_SEGMENT_END_LIQUIDATION",
        )


class WalkForwardAndRiskTests(unittest.TestCase):
    def test_12032_eligible_four_hour_candles_split_after_warmup(self):
        windows = _windows(12032)
        self.assertEqual(len(windows), 6)
        self.assertEqual(
            [(item["start_index"], item["end_index"]) for item in windows[:5]],
            [(0, 1925), (1925, 3850), (3850, 5775), (5775, 7700), (7700, 9625)],
        )
        self.assertEqual(
            (windows[5]["start_index"], windows[5]["end_index"]),
            (9625, 12032),
        )

    def test_1172_daily_eligible_candles_remain_insufficient_candidates(self):
        windows = _windows(1172)
        self.assertEqual(windows[0]["end_index"], 187)
        self.assertEqual(
            (windows[5]["start_index"], windows[5]["end_index"]),
            (937, 1172),
        )

    def test_drawdown_is_measured_against_twenty_dollar_reference_capital(self):
        metrics = _trade_metrics([
            {"net_pnl_usd": 1.0, "bars_held": 2, "exit_reason": "TARGET"},
            {"net_pnl_usd": -2.0, "bars_held": 3, "exit_reason": "STOP"},
        ])
        self.assertEqual(metrics["net_profit_usd"], -1.0)
        self.assertEqual(
            metrics["max_drawdown_pct_of_initial_reference_capital"],
            10.0,
        )


if __name__ == "__main__":
    unittest.main()
