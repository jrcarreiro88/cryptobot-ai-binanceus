import unittest
from decimal import Decimal as D

from btc_inventory import (
    MarketRules, account_fill, plan_btc_rebuy, plan_btc_sell,
    reconcile_btc_inventory,
)


class BTCInventoryTests(unittest.TestCase):
    def setUp(self):
        self.rules = MarketRules(
            step_size=D("0.00001"), min_qty=D("0.00001"),
            min_notional=D("1"), max_qty=D("2"),
        )

    def test_sell_uses_free_btc_only_and_respects_risk_cap(self):
        plan = plan_btc_sell(
            free_btc=D("0.01"), locked_btc=D("0.5"), price=D("100000"),
            rules=self.rules, max_notional=D("20"), risk_notional=D("12"),
            signal="SELL",
        )
        self.assertEqual(plan.quantity, D("0.00012"))
        self.assertEqual(plan.notional, D("12"))

    def test_sell_hold_does_not_create_order(self):
        plan = plan_btc_sell(
            free_btc=D("1"), locked_btc=D("0"), price=D("100000"),
            rules=self.rules, max_notional=D("20"), risk_notional=D("20"),
            signal="HOLD",
        )
        self.assertEqual(plan.quantity, D("0"))

    def test_sell_below_minimum_notional_holds(self):
        plan = plan_btc_sell(
            free_btc=D("0.00001"), locked_btc=D("0"), price=D("10000"),
            rules=self.rules, max_notional=D("20"), risk_notional=D("20"),
            signal="SELL",
        )
        self.assertEqual(plan.quantity, D("0"))

    def test_buyback_uses_minimum_of_free_usd_proceeds_and_cap(self):
        plan = plan_btc_rebuy(
            free_usd=D("15"), sale_proceeds=D("13"), price=D("100000"),
            rules=self.rules, max_notional=D("20"), signal="BUY",
            quote_fee_reserve=D("0.10"),
        )
        self.assertEqual(plan.quote_budget, D("12.90"))

    def test_buyback_hold_and_insufficient_usd(self):
        held = plan_btc_rebuy(
            free_usd=D("20"), sale_proceeds=D("20"), price=D("100000"),
            rules=self.rules, max_notional=D("20"), signal="HOLD",
        )
        too_small = plan_btc_rebuy(
            free_usd=D("0.50"), sale_proceeds=D("0.50"), price=D("100000"),
            rules=self.rules, max_notional=D("20"), signal="BUY",
        )
        self.assertEqual(held.quote_budget, D("0"))
        self.assertEqual(too_small.quote_budget, D("0"))

    def test_fill_accounting_handles_btc_and_usd_fees(self):
        fill = account_fill(
            {"executedQty": "0", "cummulativeQuoteQty": "0"},
            [
                {"qty": "0.001", "price": "100000", "quoteQty": "100",
                 "commission": "0.000001", "commissionAsset": "BTC"},
                {"qty": "0.001", "price": "100000", "quoteQty": "100",
                 "commission": "0.10", "commissionAsset": "USD"},
            ],
        )
        self.assertEqual(fill.net_base, D("0.001999"))
        self.assertEqual(fill.net_quote, D("199.90"))

    def test_reconciliation_accepts_expected_balance_deltas(self):
        ok, message = reconcile_btc_inventory(
            before_free_btc=D("0.01"), before_free_usd=D("0"),
            after_free_btc=D("0.009"), after_free_usd=D("99.90"),
            expected_btc_delta=D("-0.001"), expected_usd_delta=D("99.90"),
        )
        self.assertTrue(ok)

    def test_reconciliation_fails_closed_on_balance_mismatch(self):
        ok, message = reconcile_btc_inventory(
            before_free_btc=D("0.01"), before_free_usd=D("0"),
            after_free_btc=D("0.008"), after_free_usd=D("99.90"),
            expected_btc_delta=D("-0.001"), expected_usd_delta=D("99.90"),
        )
        self.assertFalse(ok)
        self.assertIn("pausada", message)


if __name__ == "__main__":
    unittest.main()
