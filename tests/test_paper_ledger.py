import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from paper_ledger import PaperLedger


class PaperLedgerTests(unittest.TestCase):
    def test_persists_balances_and_duplicate_id_across_restart(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "paper.sqlite"
            ledger = PaperLedger(path, "25")
            ledger.record_fill("buy-1", "BUY", "0.001", "10",
                               {"fill_price": "10000", "fee_usd": "0.02"})
            restarted = PaperLedger(path, "25")
            self.assertEqual(restarted.balances(),
                             {"cash_usd": Decimal("15"), "btc": Decimal("0.001")})
            with self.assertRaises(Exception):
                restarted.record_fill("buy-1", "BUY", "0.001", "10", {})
            self.assertEqual(restarted.balances()["btc"], Decimal("0.001"))

    def test_sell_must_liquidate_exact_entire_balance(self):
        with tempfile.TemporaryDirectory() as folder:
            ledger = PaperLedger(Path(folder) / "paper.sqlite", "25")
            ledger.record_fill("buy-1", "BUY", "0.001", "10", {})
            with self.assertRaisesRegex(ValueError, "exatamente todo"):
                ledger.record_fill("sell-part", "SELL", "0.0005", "5", {})
            ledger.record_fill("sell-all", "SELL", "0.001", "11", {})
            self.assertEqual(ledger.balances()["btc"], Decimal("0"))
            self.assertEqual(ledger.balances()["cash_usd"], Decimal("26"))


if __name__ == "__main__":
    unittest.main()
