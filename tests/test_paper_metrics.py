import unittest

from paper_metrics import realized_fifo_metrics


class PaperMetricsTests(unittest.TestCase):
    def test_fifo_realized_profit_and_loss_include_net_fill_costs(self):
        ledger = [
            {"action": "BUY", "btc_delta": 1.0, "quote_spent_usd": 100.0},
            {"action": "SELL", "btc_sold": 0.4, "net_usd": 48.0},
            {"action": "SELL", "btc_sold": 0.6, "net_usd": 72.0},
        ]
        result = realized_fifo_metrics(ledger)
        self.assertEqual(result["status"], "OK")
        self.assertAlmostEqual(result["realized_net_pnl_usd"], 20.0)
        self.assertAlmostEqual(result["profit_factor"], float("inf"))
        self.assertEqual(result["realized_trade_count"], 2)
        self.assertAlmostEqual(result["open_btc_lots"], 0.0)

    def test_fifo_partial_sell_keeps_remaining_cost_basis(self):
        ledger = [
            {"action": "BUY", "btc_delta": 2.0, "quote_spent_usd": 200.0},
            {"action": "SELL", "btc_sold": 1.0, "net_usd": 80.0},
        ]
        result = realized_fifo_metrics(ledger)
        self.assertAlmostEqual(result["realized_net_pnl_usd"], -20.0)
        self.assertAlmostEqual(result["gross_loss_usd"], 20.0)
        self.assertEqual(result["profit_factor"], 0.0)
        self.assertAlmostEqual(result["open_btc_lots"], 1.0)

    def test_requires_cost_basis_for_preexisting_btc(self):
        result = realized_fifo_metrics([], initial_btc=0.01)
        self.assertEqual(result["status"], "UNAVAILABLE")


if __name__ == "__main__":
    unittest.main()
