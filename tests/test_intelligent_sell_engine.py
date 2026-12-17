import unittest

from intelligent_sell_engine import evaluate_sell_intelligence


def candles():
    rows = []
    for index in range(15):
        rows.append({
            "timestamp": index * 300_000,
            "open": 100.0,
            "high": 101.0,
            "low": 99.0,
            "close": 100.0,
            "volume": 10.0,
        })
    return rows


class IntelligentSellEngineValidationTests(unittest.TestCase):
    def test_string_and_negative_timestamps_fail_closed(self):
        rows = candles()
        rows[-2]["timestamp"] = 9
        rows[-1]["timestamp"] = "10"
        result = evaluate_sell_intelligence(rows, free_btc=0.01)
        self.assertEqual(result["action"], "HOLD")
        rows = candles()
        rows[0]["timestamp"] = -1
        result = evaluate_sell_intelligence(rows, free_btc=0.01)
        self.assertEqual(result["action"], "HOLD")

    def test_duplicate_or_reversed_timestamps_fail_closed(self):
        rows = candles()
        rows[-1]["timestamp"] = rows[-2]["timestamp"]
        result = evaluate_sell_intelligence(rows, free_btc=0.01)
        self.assertEqual(result["action"], "HOLD")
        self.assertEqual(result["reason"], "invalid_market_data_or_inventory")

    def test_mixed_timestamp_types_fail_closed(self):
        rows = candles()
        rows[-1]["timestamp"] = str(rows[-1]["timestamp"])
        result = evaluate_sell_intelligence(rows, free_btc=0.01)
        self.assertEqual(result["action"], "HOLD")
        self.assertEqual(result["reason"], "invalid_market_data_or_inventory")

    def test_boolean_ohlcv_values_fail_closed(self):
        for field in ("open", "high", "low", "close", "volume"):
            rows = candles()
            rows[-1][field] = True
            result = evaluate_sell_intelligence(rows, free_btc=0.01)
            self.assertEqual(result["action"], "HOLD")
            self.assertEqual(result["reason"], "invalid_market_data_or_inventory")

    def test_missing_timestamp_fails_closed(self):
        rows = candles()
        del rows[-1]["timestamp"]
        result = evaluate_sell_intelligence(rows, free_btc=0.01)
        self.assertEqual(result["action"], "HOLD")
        self.assertEqual(result["reason"], "invalid_market_data_or_inventory")

    def test_boolean_or_non_integer_confirmation_count_is_rejected(self):
        for value in (True, 1.5, 0):
            result = evaluate_sell_intelligence(
                candles(), free_btc=0.01, min_bearish_confirmations=value
            )
            self.assertEqual(result["action"], "HOLD")
            self.assertEqual(result["reason"], "invalid_configuration")

    def test_nonfinite_or_boolean_cost_configuration_is_rejected(self):
        for value in (float("nan"), float("inf"), True):
            result = evaluate_sell_intelligence(
                candles(), free_btc=0.01, fee_rate_per_side=value
            )
            self.assertEqual(result["action"], "HOLD")
            self.assertEqual(result["reason"], "invalid_configuration")

    def test_boolean_and_string_inventory_fail_closed(self):
        for amount in (True, False, "0.01", None):
            result = evaluate_sell_intelligence(candles(), free_btc=amount)
            self.assertEqual(result["action"], "HOLD")
            self.assertEqual(result["sellable_btc"], 0.0)

    def test_short_or_negative_inventory_never_generates_sell(self):
        for amount in (0.0, -0.01):
            result = evaluate_sell_intelligence(candles(), free_btc=amount)
            self.assertEqual(result["action"], "HOLD")
            self.assertEqual(result["sellable_btc"], 0.0)


if __name__ == "__main__":
    unittest.main()
