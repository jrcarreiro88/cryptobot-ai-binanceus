import sys
import types
import unittest

sys.modules.setdefault("ccxt", types.ModuleType("ccxt"))

from bot import calculate_cci, multi_timeframe_decision, should_process_closed_candle, mark_closed_candle_processed, closed_ohlcv_candles


class CciStrategyTests(unittest.TestCase):
    def make_results(self, average, previous=None, previous_close=None, close=None):
        if close is None:
            close = 97.0 if average <= -100 else (103.0 if average >= 100 else 100.0)
        return {"1m": {"close": close, "previous_close": previous_close, "indicators": {
            "cci14": average, "cci_average": average, "cci_average_prev": previous,
            "cci_average_type": "SMA", "atr14": 1.0,
            "bollinger_mid": 100.0, "bollinger_lower": 98.0,
            "bollinger_upper": 102.0, "bollinger_mult": 2.6,
            "volume_confirmed": False, "trend": "neutral"
        }}}

    def test_buy_on_cci_oversold_lower_band_touch(self):
        self.assertEqual(multi_timeframe_decision(self.make_results(-100))["signal"], "BUY")
        self.assertEqual(multi_timeframe_decision(self.make_results(-190))["signal"], "BUY")

    def test_buy_on_confirmed_cci_and_price_recovery(self):
        results = self.make_results(-120, previous=-145, previous_close=99.0, close=100.0)
        self.assertEqual(multi_timeframe_decision(results)["signal"], "BUY")

    def test_no_buy_on_cci_recovery_without_price_confirmation(self):
        results = self.make_results(-120, previous=-145, previous_close=101.0, close=100.0)
        self.assertEqual(multi_timeframe_decision(results)["signal"], "WAIT")

    def test_cci_oversold_without_band_touch_or_recovery_waits(self):
        results = self.make_results(-120, previous=-110, previous_close=100.0, close=100.0)
        self.assertEqual(multi_timeframe_decision(results)["signal"], "WAIT")

    def test_sell_to_exit_long_at_cci_target(self):
        self.assertEqual(multi_timeframe_decision(self.make_results(100))["signal"], "SELL")
        self.assertEqual(multi_timeframe_decision(self.make_results(170))["signal"], "SELL")

    def test_upper_bollinger_touch_can_exit_long(self):
        results = self.make_results(0)
        results["1m"]["close"] = 103.0
        self.assertEqual(multi_timeframe_decision(results)["signal"], "SELL")

    def test_wait_between_entry_and_exit_levels(self):
        self.assertEqual(multi_timeframe_decision(self.make_results(-99.99))["signal"], "WAIT")
        self.assertEqual(multi_timeframe_decision(self.make_results(99.99))["signal"], "WAIT")

    def test_no_short_orders_on_spot(self):
        decision = multi_timeframe_decision(self.make_results(175))
        self.assertEqual(decision["signal"], "SELL")
        self.assertFalse(decision["cci"]["short_trading_supported"])

    def test_missing_cci_fails_closed(self):
        self.assertEqual(multi_timeframe_decision({"1m": {"indicators": {}}})["signal"], "WAIT")

    def test_cci_flat_market_is_zero(self):
        candles = [[i * 60000, 100, 100, 100, 100, 1] for i in range(20)]
        result = calculate_cci(candles)
        self.assertEqual(result["cci14"], 0.0)
        self.assertEqual(result["cci_average"], 0.0)

    def test_cci_returns_sma_three_by_default(self):
        candles = []
        for i in range(25):
            close = 100.0 + i * 0.1
            candles.append([i * 60000, close, close + 0.2, close - 0.2, close, 1])
        result = calculate_cci(candles)
        self.assertEqual(result["cci_average_type"], "SMA")
        self.assertIsNotNone(result["cci_average"])

    def test_candle_cursor_processes_new_closed_candle_once(self):
        state = {}
        self.assertTrue(should_process_closed_candle(state, "BTC/USD", 180))
        mark_closed_candle_processed(state, "BTC/USD", 180)
        self.assertFalse(should_process_closed_candle(state, "BTC/USD", 180))
        self.assertTrue(should_process_closed_candle(state, "BTC/USD", 240))

    def test_closed_candle_filter_keeps_only_completed_bars(self):
        candles = [[60000, 1, 2, 0.5, 1.5, 10], [120000, 1.5, 2.5, 1, 2, 12]]
        closed = closed_ohlcv_candles(candles, timeframe_ms=60000, now_ms=180000)
        self.assertEqual(len(closed), 2)


if __name__ == "__main__":
    unittest.main()
