import unittest

from intelligent_buy_engine import _sequential_breakout_retest, evaluate_buy_intelligence


def valid_candles():
    rows = []
    for index in range(25):
        price = 100.0 + index * 0.1
        rows.append({
            "timestamp": index * 300_000,
            "open": price,
            "high": price + 0.2,
            "low": price - 0.2,
            "close": price + 0.05,
            "volume": 10.0,
        })
    return rows


class IntelligentBuyConfigurationTests(unittest.TestCase):
    def test_breakout_entry_too_far_above_retest_stays_hold(self):
        rows = []
        for index in range(25):
            rows.append({
                "timestamp": index * 300_000,
                "open": 100.0,
                "high": 105.0,
                "low": 98.0,
                "close": 100.0,
                "volume": 10.0,
            })
        rows[2].update({"open": 105.0, "high": 110.0, "low": 104.0, "close": 108.0})
        rows[5].update({"open": 110.0, "high": 112.0, "low": 109.0, "close": 111.0})
        rows[6].update({"open": 110.0, "high": 111.0, "low": 108.0, "close": 109.0})
        rows[7].update({"open": 111.0, "high": 114.0, "low": 110.5, "close": 112.0})
        rows[8].update({"open": 110.2, "high": 112.0, "low": 109.8, "close": 110.5})
        rows[9].update({"open": 110.5, "high": 112.0, "low": 110.2, "close": 111.0})
        rows[10].update({"open": 111.0, "high": 113.0, "low": 110.8, "close": 112.0})
        rows[-1].update({"open": 129.0, "high": 131.0, "low": 128.5, "close": 130.0, "volume": 100.0})

        result = evaluate_buy_intelligence(rows)
        self.assertEqual(result["action"], "HOLD")
        self.assertEqual(result["reason"], "entry_too_extended_from_breakout")

    def test_later_breakout_can_succeed_after_earlier_breakout_fails(self):
        rows = []
        for index in range(12):
            rows.append({
                "timestamp": index * 300_000,
                "open": 100.0,
                "high": 102.0,
                "low": 98.0,
                "close": 100.0,
                "volume": 10.0,
            })
        # Confirm resistance at 110 using two bars on each side.
        rows[2].update({"open": 105.0, "high": 110.0, "low": 104.0, "close": 108.0})
        # First breakout fails: the next candle closes back below resistance.
        rows[5].update({"open": 110.0, "high": 112.0, "low": 109.0, "close": 111.0})
        rows[6].update({"open": 110.0, "high": 111.0, "low": 108.0, "close": 109.0})
        # A second breakout retests and holds the same resistance.
        rows[7].update({"open": 111.0, "high": 114.0, "low": 110.5, "close": 112.0})
        rows[8].update({"open": 110.2, "high": 112.0, "low": 109.8, "close": 110.5})
        rows[9].update({"open": 110.5, "high": 112.0, "low": 110.2, "close": 111.0})
        rows[10].update({"open": 111.0, "high": 113.0, "low": 110.8, "close": 112.0})
        rows[11].update({"open": 112.0, "high": 114.0, "low": 111.0, "close": 113.0})

        level, confirmed = _sequential_breakout_retest(rows)
        self.assertTrue(confirmed)
        self.assertEqual(level, 110.0)

    def test_string_and_negative_timestamps_fail_closed(self):
        rows = valid_candles()
        rows[-2]["timestamp"] = 9
        rows[-1]["timestamp"] = "10"
        result = evaluate_buy_intelligence(rows)
        self.assertEqual(result["action"], "HOLD")
        rows = valid_candles()
        rows[0]["timestamp"] = -1
        result = evaluate_buy_intelligence(rows)
        self.assertEqual(result["action"], "HOLD")

    def test_boolean_ohlcv_values_fail_closed(self):
        for field in ("open", "high", "low", "close", "volume"):
            rows = valid_candles()
            rows[-1][field] = True
            result = evaluate_buy_intelligence(rows)
            self.assertEqual(result["action"], "HOLD")
            self.assertEqual(result["reason"], "insufficient_or_invalid_closed_candles")

    def test_missing_timestamp_fails_closed(self):
        rows = valid_candles()
        del rows[-1]["timestamp"]
        result = evaluate_buy_intelligence(rows)
        self.assertEqual(result["action"], "HOLD")
        self.assertEqual(result["reason"], "insufficient_or_invalid_closed_candles")

    def test_nonfinite_or_boolean_fee_is_rejected(self):
        for value in (float("nan"), float("inf"), True, -0.001, 1.0):
            result = evaluate_buy_intelligence(valid_candles(), fee_rate_per_side=value)
            self.assertEqual(result["action"], "HOLD")
            self.assertEqual(result["reason"], "invalid_configuration")

    def test_invalid_slippage_is_rejected(self):
        for value in (float("nan"), float("-inf"), True, -0.1, 1.0):
            result = evaluate_buy_intelligence(valid_candles(), slippage_rate_per_side=value)
            self.assertEqual(result["action"], "HOLD")
            self.assertEqual(result["reason"], "invalid_configuration")

    def test_invalid_volume_multiple_is_rejected(self):
        for value in (float("nan"), float("inf"), True, 0, -1):
            result = evaluate_buy_intelligence(valid_candles(), volume_multiple=value)
            self.assertEqual(result["action"], "HOLD")
            self.assertEqual(result["reason"], "invalid_configuration")

    def test_invalid_minimum_net_reward_risk_is_rejected(self):
        for value in (float("nan"), float("inf"), True, 0, -1):
            result = evaluate_buy_intelligence(valid_candles(), min_net_reward_risk=value)
            self.assertEqual(result["action"], "HOLD")
            self.assertEqual(result["reason"], "invalid_configuration")

    def test_valid_configuration_keeps_execution_disabled(self):
        result = evaluate_buy_intelligence(valid_candles())
        self.assertFalse(result["execution_allowed"])


    def test_overlapping_breakouts_share_first_retest_but_later_breakout_can_retest_again(self):
        rows = []
        for index in range(13):
            rows.append({
                "timestamp": index * 300_000,
                "open": 100.0,
                "high": 105.0,
                "low": 98.0,
                "close": 100.0,
                "volume": 10.0,
            })
        rows[2].update({"open": 105.0, "high": 110.0, "low": 104.0, "close": 108.0})
        rows[5].update({"open": 110.0, "high": 112.0, "low": 109.0, "close": 111.0})
        rows[6].update({"open": 111.0, "high": 113.0, "low": 110.0, "close": 112.0})
        # The first retest is shared by both earlier breakouts and is too high
        # for the final candle to confirm.
        rows[7].update({"open": 112.0, "high": 114.0, "low": 110.5, "close": 113.0})
        # A later breakout gets its own lower retest, which the final candle confirms.
        rows[8].update({"open": 113.0, "high": 115.0, "low": 112.0, "close": 114.0})
        rows[9].update({"open": 112.0, "high": 113.0, "low": 110.5, "close": 112.0})
        rows[10].update({"open": 112.0, "high": 113.0, "low": 111.0, "close": 112.0})
        rows[11].update({"open": 112.0, "high": 113.0, "low": 111.0, "close": 112.0})
        rows[12].update({"open": 112.0, "high": 114.0, "low": 111.5, "close": 113.0})

        level, confirmed = _sequential_breakout_retest(rows)
        self.assertTrue(confirmed)
        self.assertEqual(level, 110.0)



if __name__ == "__main__":
    unittest.main()
