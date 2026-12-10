import os
import unittest
from unittest.mock import patch

from btc_1m_pro import evaluate


def make_bnf_buy_setup():
    rows = []
    base = 1_765_000_000_000
    for i in range(25):
        close = 100.0 + (0.08 if i % 2 else -0.08)
        rows.append([base + i * 60_000, 100.0, 100.15, 99.85, close, 100.0])
    rows.append([base + 25 * 60_000, 100.0, 100.1, 79.9, 80.0, 180.0])
    rows.append([base + 26 * 60_000, 82.0, 95.1, 81.9, 95.0, 160.0])
    return rows


class BnfElasticIntegrationTests(unittest.TestCase):
    def test_new_setup_is_disabled_by_default(self):
        with patch.dict(os.environ, {}, clear=True):
            result = evaluate(make_bnf_buy_setup())
        self.assertNotIn("bnf_elastic", result)
        self.assertNotEqual(result.get("strategy_source"), "bnf_elastic")

    def test_enabled_bnf_buy_overrides_base_wait_signal(self):
        with patch.dict(os.environ, {"BNF_ELASTIC_ENABLED": "true"}):
            result = evaluate(make_bnf_buy_setup())
        self.assertEqual(result["signal"], "BUY")
        self.assertEqual(result["strategy_source"], "bnf_elastic")
        self.assertEqual(result["bnf_elastic"]["signal"], "BUY")
        self.assertTrue(result["confirmed"])


if __name__ == "__main__":
    unittest.main()
