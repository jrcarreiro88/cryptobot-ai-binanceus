import unittest

from intelligent_buy_engine import evaluate_buy_intelligence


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


if __name__ == "__main__":
    unittest.main()
