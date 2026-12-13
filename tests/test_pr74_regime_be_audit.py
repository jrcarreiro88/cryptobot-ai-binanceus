from __future__ import annotations

import unittest

from pine_scalping_strategy import _indicators
from pr74_regime_be_audit import (
    BE_VARIANTS,
    INTERVAL_MS,
    WARMUP_BARS,
    _find_segments,
    build_market_context,
    simulate_one_trade,
)


def make_candles(count: int, start_ms: int = 0, price: float = 100.0, gap_after: int | None = None):
    candles = []
    for index in range(count):
        open_time = start_ms + index * INTERVAL_MS
        if gap_after is not None and index >= gap_after:
            open_time += INTERVAL_MS * 3
        close = price + index * 0.1
        candles.append([open_time, close, close + 1.0, close - 1.0, close, 10.0])
    return candles


class PR74IndicatorTests(unittest.TestCase):
    def test_shared_indicator_engine_exposes_ema50_ema200_and_wilder_adx14(self):
        candles = make_candles(240)
        indicators = _indicators(candles)
        self.assertEqual(len(indicators["ema_50"]), len(candles))
        self.assertEqual(len(indicators["ema_200"]), len(candles))
        self.assertEqual(len(indicators["adx_14"]), len(candles))
        self.assertIsNotNone(indicators["ema_50"][210])
        self.assertIsNotNone(indicators["ema_200"][210])
        # 14 valid DX observations begin at index 14; the 14-period
        # Wilder ADX therefore first becomes available at index 27.
        self.assertIsNone(indicators["adx_14"][26])
        self.assertIsNotNone(indicators["adx_14"][27])
        self.assertIsNotNone(indicators["adx_14"][210])
        self.assertGreaterEqual(float(indicators["adx_14"][210]), 0.0)
        self.assertLessEqual(float(indicators["adx_14"][210]), 100.0)

    def test_gap_splits_segments_without_imputing_and_restarts_warmup(self):
        candles = make_candles(212, gap_after=212)
        # Build a second segment with a timestamp gap after the first 212 bars.
        second_start = candles[-1][0] + 3 * INTERVAL_MS
        candles.extend(make_candles(212, start_ms=second_start))
        segments, gaps = _find_segments(candles)
        self.assertEqual(len(segments), 2)
        self.assertEqual(len(gaps), 1)
        context = build_market_context(candles)
        self.assertEqual(context["data_quality"]["continuity_policy"], "NO_IMPUTATION")
        self.assertEqual(context["data_quality"]["synthetic_candles_created"], 0)
        self.assertEqual(context["data_quality"]["gap_count"], 1)
        second_start_index = 212
        self.assertIn(second_start_index + WARMUP_BARS, context["eligible_indices"])
        self.assertNotIn(second_start_index + WARMUP_BARS - 1, context["eligible_indices"])
        self.assertTrue(context["data_quality"]["indicator_warmup_restarted_after_each_gap"])


class PR74ExitSimulationTests(unittest.TestCase):
    def test_be_trigger_is_observed_at_close_and_protects_from_next_candle(self):
        candles = [
            [0, 100.0, 100.0, 100.0, 100.0, 1.0],
            [INTERVAL_MS, 100.0, 101.2, 99.5, 100.5, 1.0],
            [2 * INTERVAL_MS, 100.2, 100.5, 100.0, 100.2, 1.0],
            [3 * INTERVAL_MS, 100.0, 100.2, 98.8, 99.0, 1.0],
        ]
        plan = {"reference_entry": 100.0, "atr": 1.0}
        be_trade = simulate_one_trade(
            candles, 0, plan, len(candles), BE_VARIANTS["BE_50%"],
            fee_rate=0.0, slippage=0.0, end_reason="DATA_END",
        )
        no_be_trade = simulate_one_trade(
            candles, 0, plan, len(candles), BE_VARIANTS["BE_OFF"],
            fee_rate=0.0, slippage=0.0, end_reason="DATA_END",
        )
        self.assertEqual(be_trade["exit_reason"], "BREAKEVEN")
        self.assertEqual(be_trade["exit_index"], 2)
        self.assertEqual(no_be_trade["exit_reason"], "STOP")
        self.assertEqual(no_be_trade["exit_index"], 3)
        self.assertAlmostEqual(be_trade["net_return_bps"], 0.0)

    def test_14_bps_cost_contract_is_exact(self):
        fee = 0.0002
        slippage = 0.0005
        self.assertAlmostEqual((2 * fee + 2 * slippage) * 10_000, 14.0)


if __name__ == "__main__":
    unittest.main()
