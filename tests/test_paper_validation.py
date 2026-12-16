import unittest
from unittest.mock import patch

from paper_validation import _attach_closed_lot_metrics, run_walk_forward_paper_validation


MINUTE = 60_000
DAY = 24 * 60 * MINUTE


def make_rows(days, gaps=()):
    gap_ranges = [(start * DAY, end * DAY) for start, end in gaps]
    rows = []
    for minute in range(days * 24 * 60):
        timestamp = minute * MINUTE
        if any(start <= timestamp < end for start, end in gap_ranges):
            continue
        rows.append({
            "timestamp": timestamp, "open": 100.0, "high": 101.0,
            "low": 99.0, "close": 100.5, "volume": 10.0,
        })
    return rows


class PaperValidationTests(unittest.TestCase):
    def test_closed_lot_metrics_are_attached_to_validation_result(self):
        result = {
            "ledger": [
                {"action": "BUY", "btc_delta": 1.0, "quote_spent_usd": 100.0},
                {"action": "SELL", "btc_sold": 0.4, "net_usd": 48.0},
                {"action": "SELL", "btc_sold": 0.6, "net_usd": 72.0},
            ]
        }
        _attach_closed_lot_metrics(result, initial_btc=0.0)
        self.assertEqual(result["realized_metrics_status"], "OK")
        self.assertEqual(result["closed_entry_lot_count"], 1)
        self.assertAlmostEqual(result["closed_entry_lot_net_pnl_usd"], 20.0)
        self.assertEqual(result["closed_entry_lot_profit_factor"], float("inf"))

    def test_preexisting_btc_without_cost_basis_fails_closed(self):
        result = {"ledger": []}
        _attach_closed_lot_metrics(result, initial_btc=0.01)
        self.assertEqual(result["realized_metrics_status"], "UNAVAILABLE")
        self.assertEqual(result["realized_metrics_reason"], "initial_btc_cost_basis_required")
        self.assertIsNone(result["closed_entry_lot_count"])


    def test_preexisting_btc_cost_basis_is_forwarded_to_closed_lot_metrics(self):
        result = {
            "ledger": [
                {"action": "SELL", "btc_sold": 0.01, "net_usd": 120.0},
            ]
        }
        _attach_closed_lot_metrics(
            result, initial_btc=0.01, initial_btc_cost_basis_usd=100.0,
        )
        self.assertEqual(result["realized_metrics_status"], "OK")
        self.assertEqual(result["closed_entry_lot_count"], 1)
        self.assertAlmostEqual(result["closed_entry_lot_net_pnl_usd"], 20.0)


    def test_missing_paper_ledger_fails_closed(self):
        result = {}
        _attach_closed_lot_metrics(result, initial_btc=0.0)
        self.assertEqual(result["realized_metrics_status"], "UNAVAILABLE")
        self.assertEqual(result["realized_metrics_reason"], "paper_ledger_missing")
        self.assertIsNone(result["closed_entry_lot_count"])

    def test_windows_use_calendar_duration_even_when_minutes_are_missing(self):
        rows = make_rows(100, gaps=((40, 50), (70, 80)))
        calls = []

        def fake_backtest(segment, **kwargs):
            calls.append((segment, kwargs))
            return {"status": "COMPLETED", "net_return_pct": 0.0}

        with patch("paper_validation.run_historical_paper_backtest", side_effect=fake_backtest):
            result = run_walk_forward_paper_validation(
                rows, warmup_bars=450, out_of_sample_days=30, holdout_days=30,
            )

        self.assertEqual(result["status"], "COMPLETED")
        self.assertEqual(result["walk_forward_window_count"], 2)
        first, second = result["walk_forward_windows"]
        self.assertEqual(first["oos_end_timestamp"] - first["oos_start_timestamp"], 30 * DAY - MINUTE)
        self.assertEqual(second["oos_end_timestamp"] - second["oos_start_timestamp"], 30 * DAY - MINUTE)
        self.assertEqual(calls[2][1]["trade_start_timestamp"], result["frozen_holdout"]["first_observed_timestamp"])
        self.assertGreater(result["frozen_holdout"]["first_observed_timestamp"], result["frozen_holdout"]["start_timestamp"])
        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[0][1]["trade_start_timestamp"], first["oos_start_timestamp"])
        self.assertEqual(calls[1][1]["trade_start_timestamp"], second["oos_start_timestamp"])
        self.assertFalse(result["parameter_fitting_performed"])

    def test_rejects_invalid_calendar_window_configuration(self):
        rows = make_rows(100)
        for value in (True, 0, -1, 1.5, "30"):
            result = run_walk_forward_paper_validation(rows, out_of_sample_days=value)
            self.assertEqual(result["status"], "REJECTED")
            self.assertEqual(result["reason"], "invalid_window_configuration")

    def test_rejects_insufficient_calendar_history(self):
        result = run_walk_forward_paper_validation(
            make_rows(60), out_of_sample_days=30, holdout_days=30,
        )
        self.assertEqual(result["status"], "REJECTED")
        self.assertEqual(result["reason"], "insufficient_history_for_warmup_oos_and_holdout")


if __name__ == "__main__":
    unittest.main()
