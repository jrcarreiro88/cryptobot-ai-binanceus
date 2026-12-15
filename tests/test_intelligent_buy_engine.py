import unittest

from intelligent_buy_engine import evaluate_buy_intelligence


def candle(open_, high, low, close, volume=100, timestamp=None):
    row = {"open": open_, "high": high, "low": low, "close": close, "volume": volume}
    if timestamp is not None:
        row["timestamp"] = timestamp
    return row


class IntelligentBuyEngineTests(unittest.TestCase):
    def test_insufficient_history_fails_closed(self):
        result = evaluate_buy_intelligence([candle(10, 11, 9, 10)] * 5)
        self.assertEqual(result["action"], "HOLD")
        self.assertFalse(result["execution_allowed"])

    def test_invalid_or_duplicate_timestamp_fails_closed(self):
        rows = [candle(10, 11, 9, 10, timestamp=1) for _ in range(12)]
        result = evaluate_buy_intelligence(rows)
        self.assertEqual(result["action"], "HOLD")
        self.assertEqual(result["reason"], "insufficient_or_invalid_closed_candles")

    def test_mixed_timestamp_types_fail_closed(self):
        rows = [candle(10, 11, 9, 10, timestamp=i) for i in range(11)]
        rows.append(candle(10, 11, 9, 10, timestamp="latest"))
        result = evaluate_buy_intelligence(rows)
        self.assertEqual(result["action"], "HOLD")
        self.assertEqual(result["reason"], "insufficient_or_invalid_closed_candles")

    def test_ordinary_pullback_is_not_buy(self):
        rows = [
            candle(10, 11, 9, 10),
            candle(10, 11.5, 9.5, 10.5),
            candle(10.5, 12, 10, 11),
            candle(11, 11.7, 10.5, 11),
            candle(11, 11.4, 10, 10.7),
            candle(10.7, 11.3, 10.1, 10.8),
            candle(10.8, 11.5, 10.4, 11.2),
            candle(11.2, 11.8, 10.8, 11.4),
            candle(11.4, 11.6, 10.9, 11.1),
            candle(11.1, 11.5, 10.7, 11.0),
            candle(11.0, 11.4, 10.8, 11.1),
            candle(11.1, 11.3, 10.9, 11.0),
        ]
        self.assertEqual(evaluate_buy_intelligence(rows)["action"], "HOLD")

    def test_breakout_retest_requires_volume_and_is_research_only(self):
        rows = [
            candle(10, 10.8, 9.5, 10.2),
            candle(10.2, 11.0, 9.8, 10.7),
            candle(10.7, 11.6, 10.3, 11.2),
            candle(11.2, 11.5, 10.8, 11.0),
            candle(11.0, 11.3, 10.5, 10.9),
            candle(10.9, 11.4, 10.6, 11.1),
            candle(11.1, 11.8, 10.9, 11.5),
            candle(11.5, 13.0, 11.2, 12.5),
            candle(12.5, 12.8, 11.7, 12.0),
            candle(12.0, 12.4, 11.6, 11.9),
            candle(11.9, 12.3, 11.5, 12.0),
            candle(12.9, 13.8, 12.8, 13.4, volume=300),
        ]
        result = evaluate_buy_intelligence(rows)
        self.assertEqual(result["action"], "BUY")
        self.assertIn("breakout_retest_hold", result["evidence"])
        self.assertIn("volume_expansion", result["evidence"])
        self.assertFalse(result["execution_allowed"])
        self.assertIsNone(result["probability"])
        self.assertGreaterEqual(result["net_reward_risk"], 1.5)

    def test_breakout_without_volume_stays_hold(self):
        rows = [
            candle(10, 10.8, 9.5, 10.2),
            candle(10.2, 11.0, 9.8, 10.7),
            candle(10.7, 11.6, 10.3, 11.2),
            candle(11.2, 11.5, 10.8, 11.0),
            candle(11.0, 11.3, 10.5, 10.9),
            candle(10.9, 11.4, 10.6, 11.1),
            candle(11.1, 11.8, 10.9, 11.5),
            candle(11.5, 13.0, 11.2, 12.5),
            candle(12.5, 12.8, 11.7, 12.0),
            candle(12.0, 12.4, 11.6, 11.9),
            candle(11.9, 12.3, 11.5, 12.0),
            candle(12.9, 13.8, 12.8, 13.4, volume=100),
        ]
        result = evaluate_buy_intelligence(rows)
        self.assertEqual(result["action"], "HOLD")
        self.assertEqual(result["reason"], "no_confirmed_buy_setup")

    def test_no_setup_never_allows_execution(self):
        rows = [candle(10, 11, 9, 10, volume=100) for _ in range(12)]
        result = evaluate_buy_intelligence(rows)
        self.assertFalse(result["execution_allowed"])


    def _sequential_setup(self, retest_holds=True):
        rows = [
            candle(10.0, 10.5, 9.8, 10.2, volume=100),
            candle(10.2, 11.0, 10.0, 10.8, volume=100),
            candle(10.8, 11.5, 10.5, 11.2, volume=100),
            candle(11.2, 12.0, 10.8, 11.8, volume=100),
            candle(11.8, 11.7, 10.9, 11.3, volume=100),
            candle(11.3, 11.6, 10.9, 11.2, volume=100),
            candle(11.2, 12.8, 11.1, 12.5, volume=300),  # breakout
            candle(12.5, 12.6, 11.95, 12.2 if retest_holds else 11.8, volume=100),  # later retest
            candle(12.2, 12.45, 12.05, 12.3, volume=100),
            candle(12.3, 12.5, 12.1, 12.35, volume=100),
            candle(12.35, 12.55, 12.15, 12.4, volume=100),
            candle(12.4, 12.95, 12.25, 12.8, volume=300),  # confirmation
        ]
        return rows

    def test_breakout_retest_must_be_sequential(self):
        result = evaluate_buy_intelligence(self._sequential_setup())
        self.assertEqual(result["action"], "BUY")
        self.assertIn("breakout_confirmed_before_retest", result["evidence"])
        self.assertIn("retest_held_level", result["evidence"])
        self.assertIn("post_retest_confirmation", result["evidence"])

    def test_same_candle_breakout_and_retest_is_not_valid(self):
        rows = self._sequential_setup()
        rows[-2] = candle(12.3, 12.5, 12.1, 12.35, volume=100)
        rows[-1] = candle(11.8, 12.95, 11.7, 12.8, volume=300)
        result = evaluate_buy_intelligence(rows)
        self.assertEqual(result["action"], "HOLD")
        self.assertNotIn("breakout_retest_hold", result["evidence"])

    def test_failed_retest_close_below_level_is_not_buy(self):
        result = evaluate_buy_intelligence(self._sequential_setup(retest_holds=False))
        self.assertEqual(result["action"], "HOLD")
        self.assertNotIn("retest_held_level", result["evidence"])


if __name__ == "__main__":
    unittest.main()
