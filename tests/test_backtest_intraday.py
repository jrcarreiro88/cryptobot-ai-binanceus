import unittest
from unittest.mock import patch

from backtest_intraday import (
    CONTROL_STRATEGY, TREND_CONT_STRATEGY, _signal_at, run_backtest, walk_forward_report,
)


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
        self.assertAlmostEqual(result["cost_viability"]["round_trip_cost_bps"], 14.0)
        self.assertIn(result["cost_viability"]["status"], {"UNVIABLE_COST_RATIO", "COST_RATIO_PASSES_PRELIMINARY_CHECK"})

    def test_variant_b_dispatch_is_independent_from_original_crossovers(self):
        candles = [
            [index * 60_000, 100.0, 100.8, 99.8, 100.3, 100.0]
            for index in range(31)
        ]
        candles[-2] = [29 * 60_000, 100.0, 100.5, 100.0, 100.3, 100.0]
        candles[-1] = [30 * 60_000, 100.4, 101.2, 100.3, 101.0, 106.0]
        indicators = {
            "ema_fast": [100.0] * 31, "ema_slow": [100.2] * 31,
            "rsi": [60.0] * 31, "volume": [100.0] * 31,
            "volume_average": [100.0] * 31, "atr": [2.0] * 31,
            "mid_line": [100.2] * 31, "close": [100.3] * 31,
        }
        indicators["ema_fast"][-2:] = [100.5, 100.7]
        indicators["ema_slow"][-2:] = [100.3, 100.4]
        indicators["close"][-1] = 101.0
        indicators["volume"][-1] = 106.0

        original = _signal_at(candles, indicators, 30, strategy=CONTROL_STRATEGY)
        variant_b = _signal_at(candles, indicators, 30, strategy=TREND_CONT_STRATEGY)

        self.assertIsNone(original)
        self.assertIsNotNone(variant_b)
        self.assertEqual(variant_b["strategy"], TREND_CONT_STRATEGY)

    def test_walk_forward_reports_both_strategies_on_the_same_five_windows_and_holdout(self):
        candles = [
            [index * 60_000, 100.0, 100.8, 99.8, 100.3, 100.0]
            for index in range(80)
        ]
        size = len(candles)
        indicators = {
            "ema_fast": [100.0] * size, "ema_slow": [100.2] * size,
            "rsi": [55.0] * size, "volume": [100.0] * size,
            "volume_average": [100.0] * size, "atr": [1.0] * size,
            "mid_line": [100.2] * size, "close": [100.3] * size,
        }
        with patch("backtest_intraday._indicators", return_value=indicators):
            report = walk_forward_report(candles, periods=5, holdout_fraction=0.20)

        self.assertEqual(report["walk_forward_periods"], 5)
        self.assertEqual(len(report["development_windows"]), 5)
        self.assertEqual(len(report["variant_b"]["development_windows"]), 5)
        self.assertEqual(len(report["comparison_windows"]), 5)
        self.assertTrue(report["holdout_is_separate"])
        self.assertEqual(set(report["comparison_final_holdout"]), {
            CONTROL_STRATEGY, TREND_CONT_STRATEGY, "PINE_TREND_CONT_GUARDED",
        })
        self.assertEqual(report["variant_b"]["final_holdout"]["trades"], 0)

    def test_variant_b_backtest_uses_same_fees_slippage_and_risk_distances(self):
        candles = make_candles()
        indicators = make_indicators()
        # A valid Variant B signal on candle 23, followed by the next-bar entry.
        candles[22] = [22 * 60_000, 100.4, 100.5, 100.0, 100.3, 100.0]
        candles[23] = [23 * 60_000, 100.4, 101.2, 100.3, 101.0, 106.0]
        indicators["ema_fast"] = [100.0] * len(candles)
        indicators["ema_slow"] = [100.2] * len(candles)
        indicators["ema_fast"][22] = 100.5
        indicators["ema_fast"][23] = 100.7
        indicators["ema_slow"][22] = 100.3
        indicators["ema_slow"][23] = 100.4
        indicators["close"][22] = 100.3
        indicators["close"][23] = 101.0
        indicators["mid_line"] = [100.2] * len(candles)
        indicators["rsi"] = [60.0] * len(candles)
        indicators["volume_average"] = [100.0] * len(candles)
        indicators["volume"] = [100.0] * len(candles)
        indicators["volume"][23] = 106.0
        indicators["atr"] = [2.0] * len(candles)
        # A following candle triggers the target, ensuring a completed trade.
        candles[24] = [24 * 60_000, 101.2, 104.5, 101.0, 104.0, 100.0]
        indicators["high"][24] = 104.5
        indicators["low"][24] = 101.0
        with patch("backtest_intraday._indicators", return_value=indicators):
            result = run_backtest(
                candles, fee_rate=0.0002, slippage=0.0005,
                strategy=TREND_CONT_STRATEGY,
            )

        self.assertEqual(result["assumptions"]["strategy"], TREND_CONT_STRATEGY)
        self.assertEqual(result["trades"], 1)
        trade = result["trade_log"][0]
        self.assertEqual(trade["setup_type"], "PULLBACK_CONTINUATION")
        self.assertAlmostEqual(trade["stop"], 100.0)
        self.assertAlmostEqual(trade["target"], 103.0)
        self.assertGreater(result["fees_usd"], 0)
        self.assertGreater(result["average_net_pnl_per_trade_usd"], 0)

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
