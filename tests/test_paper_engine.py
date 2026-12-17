import unittest

from paper_engine import PaperEngine


class PaperEngineTests(unittest.TestCase):
    def setUp(self):
        self.paper = PaperEngine(
            initial_usd=100.0,
            fee_rate=0.001,
            slippage_rate=0.002,
        )

    def test_buy_uses_adverse_fill_fee_and_never_calls_exchange(self):
        result = self.paper.process_decision(
            action="BUY", price=10_000.0, timestamp=1_700_000_000_000,
            quote_amount=50.0,
        )
        self.assertEqual(result["status"], "FILLED")
        self.assertAlmostEqual(result["fill_price"], 10_020.0)
        self.assertAlmostEqual(result["fee_usd"], 0.05)
        self.assertAlmostEqual(result["btc_delta"], 49.95 / 10_020.0)
        self.assertAlmostEqual(self.paper.usd_balance, 50.0)
        self.assertEqual(result["mode"], "PAPER")
        self.assertEqual(len(self.paper.ledger), 1)

    def test_sell_applies_adverse_fill_and_fee_and_preserves_remaining_inventory(self):
        paper = PaperEngine(
            initial_usd=0.0, initial_btc=0.02,
            fee_rate=0.001, slippage_rate=0.002,
        )
        result = paper.process_decision(
            action="SELL", price=10_000.0, timestamp=1_700_000_000_000,
            sell_btc=0.01,
        )
        self.assertEqual(result["status"], "FILLED")
        self.assertAlmostEqual(result["fill_price"], 9_980.0)
        self.assertAlmostEqual(result["gross_usd"], 99.8)
        self.assertAlmostEqual(result["fee_usd"], 0.0998)
        self.assertAlmostEqual(result["net_usd"], 99.7002)
        self.assertAlmostEqual(paper.btc_balance, 0.01)
        self.assertAlmostEqual(paper.usd_balance, 99.7002)

    def test_sell_cannot_exceed_free_btc(self):
        result = self.paper.process_decision(
            action="SELL", price=10_000.0, timestamp=1_700_000_000_000,
            sell_btc=0.01,
        )
        self.assertEqual(result["status"], "REJECTED")
        self.assertEqual(self.paper.btc_balance, 0.0)
        self.assertEqual(self.paper.usd_balance, 100.0)
        self.assertEqual(self.paper.ledger, [])

    def test_duplicate_candle_is_not_processed_twice(self):
        kwargs = dict(action="BUY", price=10_000.0, timestamp=1_700_000_000_000, quote_amount=20.0)
        first = self.paper.process_decision(**kwargs)
        second = self.paper.process_decision(**kwargs)
        self.assertEqual(first["status"], "FILLED")
        self.assertEqual(second["status"], "REJECTED")
        self.assertEqual(second["reason"], "duplicate_or_stale_candle")
        self.assertEqual(len(self.paper.ledger), 1)

    def test_hold_does_not_change_balances(self):
        result = self.paper.process_decision(
            action="HOLD", price=10_000.0, timestamp=1_700_000_000_000,
        )
        self.assertEqual(result["status"], "NO_TRADE")
        self.assertEqual(self.paper.usd_balance, 100.0)
        self.assertEqual(self.paper.btc_balance, 0.0)
        self.assertEqual(self.paper.ledger, [])

    def test_snapshot_marks_btc_without_changing_balances(self):
        paper = PaperEngine(
            initial_usd=25.0, initial_btc=0.002,
            fee_rate=0.001, slippage_rate=0.002,
        )
        snapshot = paper.snapshot(10_000.0)
        self.assertEqual(snapshot["mode"], "PAPER")
        self.assertAlmostEqual(snapshot["equity_usd"], 45.0)
        self.assertAlmostEqual(paper.usd_balance, 25.0)
        self.assertAlmostEqual(paper.btc_balance, 0.002)

    def test_malformed_actions_are_rejected_without_raising(self):
        for action in (None, True, [], {}, 1):
            result = self.paper.process_decision(
                action=action, price=10_000.0, timestamp=1_700_000_000_000,
                quote_amount=10.0,
            )
            self.assertEqual(result["status"], "REJECTED")
            self.assertEqual(result["reason"], "invalid_action")
        self.assertEqual(self.paper.ledger, [])
        self.assertEqual(self.paper.usd_balance, 100.0)

    def test_invalid_and_boolean_trade_values_are_rejected(self):
        for price in (0, float("nan"), float("inf"), True):
            result = self.paper.process_decision(
                action="BUY", price=price, timestamp=1_700_000_000_000,
                quote_amount=10.0,
            )
            self.assertEqual(result["status"], "REJECTED")
        result = self.paper.process_decision(
            action="BUY", price=10_000.0, timestamp=1_700_000_000_000,
            quote_amount=True,
        )
        self.assertEqual(result["status"], "REJECTED")
        self.assertEqual(self.paper.usd_balance, 100.0)
        self.assertEqual(self.paper.btc_balance, 0.0)


if __name__ == "__main__":
    unittest.main()
