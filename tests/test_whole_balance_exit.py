import unittest
from decimal import Decimal

from whole_balance_exit import plan_whole_free_btc_exit


class WholeFreeBtcExitPlanTests(unittest.TestCase):
    def setUp(self):
        self.rules = {
            "market_step_size": Decimal("0.000001"),
            "market_min_qty": Decimal("0.000001"),
            "market_max_qty": Decimal("10"),
            "min_notional": Decimal("1"),
            "market_max_notional": Decimal("1000000"),
        }

    def test_accepts_exact_entire_free_balance(self):
        plan = plan_whole_free_btc_exit("0.001234", "50000", self.rules)
        self.assertEqual(plan.quantity, Decimal("0.001234"))
        self.assertEqual(plan.estimated_notional, Decimal("61.700000"))

    def test_rejects_unaligned_balance_instead_of_rounding_down(self):
        with self.assertRaisesRegex(ValueError, "venda parcial"):
            plan_whole_free_btc_exit("0.0012345", "50000", self.rules)

    def test_rejects_positive_balance_below_market_minimum(self):
        rules = dict(self.rules)
        rules["market_min_qty"] = Decimal("0.000002")
        with self.assertRaisesRegex(ValueError, "minQty"):
            plan_whole_free_btc_exit("0.000001", "50000", rules)

    def test_rejects_total_below_minimum_notional(self):
        with self.assertRaisesRegex(ValueError, "mínimo negociável"):
            plan_whole_free_btc_exit("0.00001", "50000", self.rules)

    def test_rejects_quantity_above_market_maximum(self):
        with self.assertRaisesRegex(ValueError, "maxQty"):
            plan_whole_free_btc_exit("11", "50000", self.rules)

    def test_rejects_missing_or_invalid_step_size(self):
        with self.assertRaisesRegex(ValueError, "stepSize"):
            plan_whole_free_btc_exit("0.001", "50000", {"market_step_size": "0"})

    def test_rejects_notional_above_market_maximum(self):
        with self.assertRaisesRegex(ValueError, "máximo"):
            plan_whole_free_btc_exit("1", "2000000", self.rules)


if __name__ == "__main__":
    unittest.main()
