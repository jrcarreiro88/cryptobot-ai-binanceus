import unittest

from market_regime_intelligence import classify_market_regime


def candles():
    return [
        {
            "timestamp": index * 300_000,
            "open": 100.0,
            "high": 101.0,
            "low": 99.0,
            "close": 100.0,
            "volume": 10.0,
        }
        for index in range(40)
    ]


class MarketRegimeValidationTests(unittest.TestCase):
    def test_valid_timestamped_candles_are_classified(self):
        result = classify_market_regime(candles())
        self.assertEqual(result["regime"], "RANGE")
        self.assertFalse(result["execution_allowed"])

    def test_invalid_timestamp_sequences_fail_closed(self):
        mutations = []
        rows = candles()
        rows[-1]["timestamp"] = "11700000"
        mutations.append(rows)

        rows = candles()
        rows[0]["timestamp"] = -1
        mutations.append(rows)

        rows = candles()
        rows[-1]["timestamp"] = rows[-2]["timestamp"]
        mutations.append(rows)

        rows = candles()
        rows[-1]["timestamp"] = rows[-2]["timestamp"] - 1
        mutations.append(rows)

        rows = candles()
        rows[-1]["timestamp"] = True
        mutations.append(rows)

        for rows in mutations:
            with self.subTest(last_timestamp=rows[-1]["timestamp"]):
                result = classify_market_regime(rows)
                self.assertEqual(result["regime"], "UNKNOWN")
                self.assertFalse(result["allow_buy_research"])
                self.assertFalse(result["allow_sell_research"])
                self.assertFalse(result["execution_allowed"])

    def test_missing_timestamp_fails_closed(self):
        rows = candles()
        del rows[-1]["timestamp"]
        result = classify_market_regime(rows)
        self.assertEqual(result["regime"], "UNKNOWN")
        self.assertFalse(result["allow_buy_research"])
        self.assertFalse(result["allow_sell_research"])

    def test_invalid_configuration_types_fail_closed(self):
        invalid = (
            {"volatility_window": True},
            {"volatility_window": 5.5},
            {"high_volatility_multiple": True},
            {"high_volatility_multiple": "2.0"},
            {"high_volatility_multiple": float("nan")},
            {"trend_efficiency_threshold": True},
            {"trend_efficiency_threshold": "0.35"},
            {"trend_efficiency_threshold": float("inf")},
        )
        for config in invalid:
            with self.subTest(config=config):
                result = classify_market_regime(candles(), **config)
                self.assertEqual(result["regime"], "UNKNOWN")
                self.assertEqual(result["reason"], "invalid_configuration")
                self.assertFalse(result["execution_allowed"])


if __name__ == "__main__":
    unittest.main()
