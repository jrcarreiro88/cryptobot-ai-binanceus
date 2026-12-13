from __future__ import annotations

import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from pr76_mean_rev_a1_30m import (
    INTERVAL_MS,
    WARMUP_BARS,
    _backtest_period_segment,
    _build_indicators,
    _deduplicate_sort,
    _gap_report,
    _trade_metrics,
    _windows,
    generate_mean_rev_signals,
)


def candle(index: int, open_price: float = 100.0, high: float = 101.0,
           low: float = 99.0, close: float = 100.0, volume: float = 10.0):
    return [index * INTERVAL_MS, open_price, high, low, close, volume]


class WarmupAndSignalTests(unittest.TestCase):
    def test_signal_generation_never_begins_before_1000_continuous_candles(self):
        size = WARMUP_BARS + 3
        candles = [candle(i) for i in range(size)]
        indicators = {
            "ema_200": [90.0] * size,
            "bb_lower_20_2": [95.0] * size,
            "rsi": [50.0] * size,
            "atr": [1.0] * size,
            "ema20": [100.0] * size,
        }
        candles[WARMUP_BARS - 1][4] = 90.0
        indicators["bb_lower_20_2"][WARMUP_BARS - 1] = 95.0
        indicators["rsi"][WARMUP_BARS - 1] = 34.0
        candles[WARMUP_BARS][1] = 99.0
        candles[WARMUP_BARS][4] = 100.0
        with patch("pr76_mean_rev_a1_30m._indicators", return_value=indicators):
            signals = generate_mean_rev_signals(candles, indicators)
        self.assertIn(WARMUP_BARS, signals)
        self.assertNotIn(WARMUP_BARS - 1, signals)

    def test_signal_requires_all_frozen_conditions(self):
        size = WARMUP_BARS + 3
        candles = [candle(i) for i in range(size)]
        indicators = {
            "ema_200": [90.0] * size,
            "bb_lower_20_2": [95.0] * size,
            "rsi": [50.0] * size,
            "atr": [1.0] * size,
            "ema20": [100.0] * size,
        }
        candles[WARMUP_BARS - 1][4] = 94.0
        indicators["rsi"][WARMUP_BARS - 1] = 35.0
        candles[WARMUP_BARS][1] = 99.0
        candles[WARMUP_BARS][4] = 100.0
        signals = generate_mean_rev_signals(candles, indicators)
        self.assertNotIn(WARMUP_BARS, signals)


class DataIntegrityTests(unittest.TestCase):
    def test_gap_splits_series_and_no_candle_is_imputed(self):
        rows = [candle(0), candle(1), candle(3)]
        gaps, segments = _gap_report(rows)
        self.assertEqual(len(gaps), 1)
        self.assertEqual(segments, [(0, 2), (2, 3)])
        self.assertEqual(len(rows), 3)

    def test_deduplication_reports_conflicting_duplicate(self):
        first = candle(0, close=100)
        conflicting = candle(0, close=101)
        ordered, report = _deduplicate_sort([first, conflicting])
        self.assertEqual(len(ordered), 1)
        self.assertEqual(report["duplicate_rows_removed"], 1)
        self.assertEqual(report["conflicting_duplicate_count"], 1)

    def test_monthly_date_plan_is_exclusive_of_current_month(self):
        from pr76_mean_rev_a1_30m import _month_starts
        months = _month_starts(datetime(2021, 1, 1).date(), datetime(2026, 12, 13, tzinfo=timezone.utc).date().replace(day=1))
        self.assertEqual(months[0].isoformat(), "2021-01-01")
        self.assertEqual(months[-1].isoformat(), "2026-11-01")


class ExecutionTests(unittest.TestCase):
    def test_same_candle_stop_and_ema20_touch_resolves_stop_first(self):
        candles = [
            candle(0, 100, 101, 99, 100),
            candle(1, 100, 104, 98, 103),
        ]
        indicators = {"ema20": [102.0, 102.0]}
        signals = {0: {"atr": 1.0}}
        trades = _backtest_period_segment(candles, indicators, signals, 0, 2)
        self.assertEqual(len(trades), 1)
        self.assertEqual(trades[0]["exit_reason"], "STOP_TOUCH_STOP_FIRST")
        self.assertLess(trades[0]["net_pnl_usd"], 0.0)

    def test_ema20_touch_is_filled_at_the_following_open(self):
        candles = [
            candle(0, 100, 101, 99, 100),
            candle(1, 100, 101, 99, 100),
            candle(2, 101, 103, 100, 102),
            candle(3, 103, 104, 102, 103),
        ]
        indicators = {"ema20": [102.0, 102.0, 102.0, 102.0]}
        signals = {0: {"atr": 1.0}}
        trades = _backtest_period_segment(candles, indicators, signals, 0, 4)
        self.assertEqual(len(trades), 1)
        self.assertEqual(trades[0]["exit_reason"], "EMA20_NEXT_OPEN")
        self.assertEqual(trades[0]["exit_reference_price"], 103.0)

    def test_scheduled_ema_exit_loses_to_gap_through_stop_at_next_open(self):
        candles = [
            candle(0, 100, 101, 99, 100),
            candle(1, 100, 101, 99, 100),
            candle(2, 101, 103, 100, 102),
            candle(3, 98, 100, 97, 99),
        ]
        indicators = {"ema20": [102.0] * 4}
        signals = {0: {"atr": 1.0}}
        trades = _backtest_period_segment(candles, indicators, signals, 0, 4)
        self.assertEqual(trades[0]["exit_reason"], "STOP_GAP")

    def test_positions_are_liquidated_at_period_end(self):
        candles = [candle(0), candle(1), candle(2)]
        indicators = {"ema20": [200.0] * 3}
        signals = {0: {"atr": 1.0}}
        trades = _backtest_period_segment(candles, indicators, signals, 0, 3)
        self.assertEqual(len(trades), 1)
        self.assertEqual(trades[0]["exit_reason"], "PERIOD_END_LIQUIDATION")

    def test_six_chronological_windows_include_independent_last_twenty_percent(self):
        windows = _windows(1000)
        self.assertEqual(len(windows), 6)
        self.assertEqual((windows[0]["start_index"], windows[0]["end_index"]), (0, 160))
        self.assertEqual((windows[4]["start_index"], windows[4]["end_index"]), (640, 800))
        self.assertEqual((windows[5]["start_index"], windows[5]["end_index"]), (800, 1000))
        self.assertEqual(windows[5]["role"], "INDEPENDENT_FINAL_HOLDOUT")

    def test_trade_metrics_use_20_dollar_reference_capital_and_net_results(self):
        trades = [
            {"net_pnl_usd": 1.0, "bars_held": 2, "exit_reason": "TARGET"},
            {"net_pnl_usd": -2.0, "bars_held": 3, "exit_reason": "STOP"},
        ]
        metrics = _trade_metrics(trades)
        self.assertEqual(metrics["completed_trade_count"], 2)
        self.assertEqual(metrics["net_profit_usd"], -1.0)
        self.assertEqual(metrics["max_drawdown_pct_of_initial_reference_capital"], 10.0)


if __name__ == "__main__":
    unittest.main()
