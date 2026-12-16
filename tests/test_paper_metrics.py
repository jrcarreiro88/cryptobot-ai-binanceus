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
        self.assertEqual(result["closed_entry_lot_count"], 1)
        self.assertAlmostEqual(result["closed_entry_lot_net_pnl_usd"], 20.0)
        self.assertAlmostEqual(result["open_btc_lots"], 0.0)

    def test_partial_sells_aggregate_into_one_closed_entry_lot(self):
        ledger = [
            {"action": "BUY", "btc_delta": 1.0, "quote_spent_usd": 100.0},
            {"action": "SELL", "btc_sold": 0.25, "net_usd": 20.0},
            {"action": "SELL", "btc_sold": 0.75, "net_usd": 90.0},
        ]
        result = realized_fifo_metrics(ledger)
        self.assertEqual(result["realized_trade_count"], 2)
        self.assertEqual(result["closed_entry_lot_count"], 1)
        self.assertAlmostEqual(result["closed_entry_lot_net_pnl_usd"], 10.0)
        self.assertEqual(result["closed_entry_lot_winning_count"], 1)
        self.assertEqual(result["closed_entry_lot_losing_count"], 0)

    def test_two_buy_lots_remain_two_distinct_closed_entry_lots(self):
        ledger = [
            {"action": "BUY", "btc_delta": 1.0, "quote_spent_usd": 100.0},
            {"action": "BUY", "btc_delta": 1.0, "quote_spent_usd": 100.0},
            {"action": "SELL", "btc_sold": 2.0, "net_usd": 220.0},
        ]
        result = realized_fifo_metrics(ledger)
        self.assertEqual(result["closed_entry_lot_count"], 2)
        self.assertAlmostEqual(result["closed_entry_lot_net_pnl_usd"], 20.0)
        self.assertEqual(result["closed_entry_lot_profit_factor"], float("inf"))

    def test_partial_sell_keeps_remaining_cost_basis_and_is_not_closed(self):
        ledger = [
            {"action": "BUY", "btc_delta": 2.0, "quote_spent_usd": 200.0},
            {"action": "SELL", "btc_sold": 1.0, "net_usd": 80.0},
        ]
        result = realized_fifo_metrics(ledger)
        self.assertAlmostEqual(result["realized_net_pnl_usd"], -20.0)
        self.assertAlmostEqual(result["gross_loss_usd"], 20.0)
        self.assertEqual(result["profit_factor"], 0.0)
        self.assertEqual(result["closed_entry_lot_count"], 0)
        self.assertAlmostEqual(result["open_btc_lots"], 1.0)

    def test_malformed_ledger_container_fails_closed(self):
        for ledger in (None, {}, "not-a-ledger", 123):
            with self.subTest(ledger=ledger):
                result = realized_fifo_metrics(ledger)
                self.assertEqual(result["status"], "REJECTED")
                self.assertEqual(result["reason"], "invalid_ledger")

    def test_requires_cost_basis_for_preexisting_btc(self):
        result = realized_fifo_metrics([], initial_btc=0.01)
        self.assertEqual(result["status"], "UNAVAILABLE")


if __name__ == "__main__":
    unittest.main()
