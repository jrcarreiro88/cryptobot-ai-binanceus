import unittest
from turtle_order_recovery import reconcile_order_snapshot


class TurtleOrderRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.pending = {
            "symbol": "BTC/USD", "side": "buy", "client_order_id": "turtle-123",
            "amount": 0.0002, "applied_filled": 0.0,
        }

    def test_missing_order_stays_pending_and_never_authorizes_retry(self):
        result = reconcile_order_snapshot(self.pending, None)
        self.assertEqual(result["action"], "KEEP_PENDING")
        self.assertFalse(result["terminal"])
        self.assertEqual(result["pending"]["client_order_id"], "turtle-123")

    def test_partial_fill_is_applied_once_and_pending_remains(self):
        order = {"id": "77", "clientOrderId": "turtle-123", "symbol": "BTC/USD",
                 "side": "buy", "status": "open", "filled": 0.0001}
        first = reconcile_order_snapshot(self.pending, order)
        self.assertEqual(first["action"], "APPLY_PARTIAL_FILL")
        self.assertAlmostEqual(first["fill_delta"], 0.0001)
        second = reconcile_order_snapshot(first["pending"], order)
        self.assertEqual(second["action"], "KEEP_PENDING")
        self.assertEqual(second["fill_delta"], 0.0)

    def test_final_fill_clears_pending_only_after_returning_unapplied_delta(self):
        order = {"id": "77", "clientOrderId": "turtle-123", "symbol": "BTC/USD",
                 "side": "buy", "status": "closed", "filled": 0.0002}
        result = reconcile_order_snapshot(self.pending, order)
        self.assertEqual(result["action"], "APPLY_FINAL_FILL")
        self.assertTrue(result["terminal"])
        self.assertIsNone(result["pending"])
        self.assertAlmostEqual(result["fill_delta"], 0.0002)

    def test_cancelled_partial_fill_still_returns_fill_to_reconcile(self):
        order = {"id": "77", "clientOrderId": "turtle-123", "symbol": "BTC/USD",
                 "side": "buy", "status": "canceled", "filled": 0.00005}
        result = reconcile_order_snapshot(self.pending, order)
        self.assertEqual(result["action"], "APPLY_FINAL_FILL")
        self.assertAlmostEqual(result["fill_delta"], 0.00005)

    def test_wrong_order_identity_fails_closed(self):
        order = {"id": "88", "clientOrderId": "other", "symbol": "BTC/USD",
                 "side": "buy", "status": "closed", "filled": 0.0002}
        with self.assertRaises(ValueError):
            reconcile_order_snapshot(self.pending, order)

    def test_cumulative_fill_cannot_move_backwards(self):
        pending = dict(self.pending, applied_filled=0.0001)
        order = {"id": "77", "clientOrderId": "turtle-123", "symbol": "BTC/USD",
                 "side": "buy", "status": "open", "filled": 0.00005}
        with self.assertRaises(ValueError):
            reconcile_order_snapshot(pending, order)


if __name__ == "__main__":
    unittest.main()
