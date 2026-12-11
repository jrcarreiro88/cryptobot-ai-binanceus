import unittest
from decimal import Decimal
from live_trader import floor_to_step, ceil_to_step

class DecimalRuleTests(unittest.TestCase):
    def test_floor_quantity_to_exchange_step(self):
        self.assertEqual(floor_to_step(Decimal("0.00123456"), Decimal("0.00001")), Decimal("0.00123"))

    def test_round_target_up_to_tick(self):
        self.assertEqual(ceil_to_step(Decimal("102.001"), Decimal("0.01")), Decimal("102.01"))

    def test_round_stop_down_to_tick(self):
        self.assertEqual(floor_to_step(Decimal("98.009"), Decimal("0.01")), Decimal("98.00"))

    def test_invalid_step_rejected(self):
        with self.assertRaises(ValueError):
            floor_to_step(Decimal("1"), Decimal("0"))

if __name__ == "__main__":
    unittest.main()
