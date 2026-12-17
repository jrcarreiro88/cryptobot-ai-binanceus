import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from neo_wilder_strategy import (
    analyze, confirmed_swings, volume_profile_poc, session_vwap_bands,
)


def ms(dt):
    return int(dt.timestamp() * 1000)


def make_daily(count=60, rising=True):
    end = datetime(2026, 12, 10, tzinfo=timezone.utc)
    rows = []
    for i in range(count):
        close = 100.0 + i if rising else 200.0 - i
        rows.append([ms(end - timedelta(days=count - 1 - i)), close - 0.2,
                     close + 1.0, close - 1.0, close, 1000.0])
    return rows


def make_15m():
    start = datetime(2026, 12, 8, tzinfo=timezone.utc)
    rows = []
    for i in range(120):
        close = 100.0 + (i * 0.03)
        rows.append([ms(start + timedelta(minutes=15 * i)), close - 0.1,
                     close + 0.4, close - 0.4, close, 100.0 + i])
    rows[-2][3] = 99.0
    rows[-2][4] = 100.0
    return rows


def make_5m():
    start = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)
    rows = []
    for i in range(30):
        close = 100.0 + (i * 0.015)
        rows.append([ms(start + timedelta(minutes=5 * i)), close - 0.1,
                     close + 0.25, close - 0.25, close, 100.0])
    rows[-2] = [rows[-2][0], 100.3, 101.0, 100.1, 100.7, 150.0]
    rows[-1] = [rows[-1][0], 100.6, 102.0, 100.4, 101.6, 220.0]
    return rows


class NeoWilderStrategyTests(unittest.TestCase):
    def test_confirmed_swings_are_only_returned_with_right_side_confirmation(self):
        candles = []
        closes = [10, 11, 12, 15, 12, 11, 8, 10, 12, 13, 12, 9, 7, 10]
        for i, close in enumerate(closes):
            candles.append([i, close, close + 0.2, close - 0.2, close, 10])
        highs, lows = confirmed_swings(candles, left=2, right=2)
        self.assertIn((3, 15.2), highs)
        self.assertIn((6, 7.8), lows)
        self.assertTrue(all(idx < len(candles) - 2 for idx, _ in highs + lows))

    def test_volume_profile_returns_price_inside_anchored_range(self):
        candles = [
            [0, 100, 101, 99, 100, 100],
            [1, 100, 101, 99, 100, 500],
            [2, 103, 104, 102, 103, 50],
        ]
        poc = volume_profile_poc(candles, 0, 2, bins=12)
        self.assertIsNotNone(poc)
        self.assertGreaterEqual(poc, 99)
        self.assertLessEqual(poc, 104)

    def test_session_vwap_bands_are_ordered(self):
        result = session_vwap_bands(make_5m())
        self.assertIsNotNone(result)
        vwap, upper, lower = result
        self.assertGreaterEqual(upper, vwap)
        self.assertLessEqual(lower, vwap)

    def test_daily_short_bias_never_opens_short_on_spot(self):
        result = analyze(make_5m(), make_15m(), make_daily(rising=False))
        self.assertEqual(result["signal"], "HOLD")
        self.assertEqual(result["daily_bias"], "SHORT")
        self.assertNotEqual(result["signal"], "SELL")
        self.assertIn("risk_regime_not_absolute_veto", result["diagnostics"]["daily_sma50"]["role"])

    def test_multi_confluence_bullish_reversal_emits_bounded_long_setup(self):
        five, fifteen, daily = make_5m(), make_15m(), make_daily()
        mocked_highs = [(46, 100.5), (76, 105.0)]
        mocked_lows = [(36, 98.0), (71, 99.5)]
        with patch("neo_wilder_strategy.confirmed_swings", return_value=(mocked_highs, mocked_lows)), \
             patch("neo_wilder_strategy._bullish_bos", return_value=(91, 103.0)), \
             patch("neo_wilder_strategy.volume_profile_poc", return_value=100.5), \
             patch("neo_wilder_strategy.session_vwap_bands", return_value=(100.6, 101.0, 100.2)), \
             patch("neo_wilder_strategy._order_block", return_value=(100.0, 100.5)):
            result = analyze(five, fifteen, daily)
        self.assertEqual(result["signal"], "BUY")
        self.assertEqual(result["daily_bias"], "LONG")
        # POC and VWAP are both confirmed, but intentionally count as one
        # independent value-area group to avoid double-counting correlated evidence.
        self.assertTrue(result["diagnostics"]["poc"]["confirmed"])
        self.assertTrue(result["diagnostics"]["vwap"]["confirmed"])
        self.assertEqual(result["confluences"], {
            "market_structure": True,
            "liquidity_sweep": False,
            "value_area_reclaim": True,
            "order_block_retest": True,
        })
        self.assertEqual(result["confluence_score"], 3)
        self.assertEqual(result["required_confluences"], 3)
        self.assertLess(result["stop_price"], result["entry_price"])
        self.assertGreater(result["target_price"], result["entry_price"])
        self.assertGreaterEqual(result["reward_risk"], 1.5)

    def test_low_confluence_holds_instead_of_forcing_a_trade(self):
        five, fifteen, daily = make_5m(), make_15m(), make_daily()
        with patch("neo_wilder_strategy.confirmed_swings", return_value=([(46, 100.5), (76, 105.0)], [(36, 98.0), (71, 99.5)])), \
             patch("neo_wilder_strategy._bullish_bos", return_value=None), \
             patch("neo_wilder_strategy.volume_profile_poc", return_value=98.0), \
             patch("neo_wilder_strategy.session_vwap_bands", return_value=(98.0, 99.0, 97.0)), \
             patch("neo_wilder_strategy._order_block", return_value=None):
            result = analyze(five, fifteen, daily)
        self.assertEqual(result["signal"], "HOLD")
        self.assertIn("Confluência intradiária insuficiente", result["reason"])

    def test_insufficient_history_holds(self):
        result = analyze(make_5m()[:10], make_15m()[:10], make_daily())
        self.assertEqual(result["signal"], "HOLD")
        self.assertIn("histórico suficiente", result["reason"])

    def test_analyze_bounds_structure_scan_to_recent_96_bars(self):
        five, daily = make_5m(), make_daily()
        long_15m = make_15m() + [
            [ms(datetime(2026, 12, 9, tzinfo=timezone.utc) + timedelta(minutes=15 * i)),
             104.0, 104.4, 103.6, 104.0, 100.0]
            for i in range(120, 220)
        ]
        with patch("neo_wilder_strategy.confirmed_swings", return_value=([], [])) as swings:
            result = analyze(five, long_15m, daily)
        self.assertEqual(len(swings.call_args.args[0]), 96)
        self.assertEqual(result["signal"], "HOLD")


if __name__ == "__main__":
    unittest.main()
