import unittest
from decimal import Decimal

from paper_execution import PaperPortfolio


class PaperExecutionTests(unittest.TestCase):
    def setUp(self):
        self.portfolio = PaperPortfolio(
            cash_usd=Decimal("25"), fee_bps=Decimal("20"),
            slippage_bps=Decimal("5"), max_exposure_usd=Decimal("20"),
            daily_loss_limit_usd=Decimal("5"),
        )

    def test_buy_applies_adverse_slippage_and_fee(self):
        order = self.portfolio.buy("10", "50000", "paper-buy-1")
        self.assertEqual(order["side"], "BUY")
        self.assertGreater(order["fill_price"], Decimal("50000"))
        self.assertEqual(order["fee_usd"], Decimal("0.020"))
        self.assertLess(self.portfolio.cash_usd, Decimal("15"))
        self.assertGreater(self.portfolio.btc, 0)

    def test_buy_rejects_over_exposure_and_insufficient_cash(self):
        with self.assertRaisesRegex(ValueError, "exposição"):
            self.portfolio.buy("21", "50000", "paper-buy-2")
        self.portfolio.cash_usd = Decimal("5")
        with self.assertRaisesRegex(ValueError, "insuficiente"):
            self.portfolio.buy("6", "50000", "paper-buy-3")

    def test_sell_all_closes_entire_paper_btc_balance(self):
        self.portfolio.btc = Decimal("0.0005")
        order = self.portfolio.sell_all("50000", "paper-sell-1")
        self.assertEqual(order["quantity_btc"], Decimal("0.0005"))
        self.assertEqual(self.portfolio.btc, Decimal("0"))
        self.assertEqual(order["side"], "SELL")
        self.assertLess(order["fill_price"], Decimal("50000"))

    def test_duplicate_client_order_id_is_rejected(self):
        self.portfolio.buy("5", "50000", "same-id")
        with self.assertRaisesRegex(ValueError, "duplicado"):
            self.portfolio.buy("5", "50000", "same-id")

    def test_rejects_invalid_price_without_mutating_balances(self):
        before = (self.portfolio.cash_usd, self.portfolio.btc)
        with self.assertRaisesRegex(ValueError, "positivos"):
            self.portfolio.buy("5", "0", "bad-price")
        self.assertEqual((self.portfolio.cash_usd, self.portfolio.btc), before)


if __name__ == "__main__":
    unittest.main()
