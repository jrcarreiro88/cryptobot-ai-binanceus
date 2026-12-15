import unittest
from unittest.mock import patch

from paper_validation import run_walk_forward_paper_validation


def make_rows(count):
    return [
        {"timestamp": i * 60_000, "open": 100.0, "high": 101.0,
         "low": 99.0, "close": 100.5, "volume": 10.0}
        for i in range(count)
    ]


class PaperValidationTests(unittest.TestCase):
    def test_creates_sequential_oos_windows_and_separate_final_holdout(self):
        calls = []

        def fake_backtest(segment, **kwargs):
            calls.append((segment, kwargs))
            return {"status": "COMPLETED", "net_return_pct": 0.0}

        with patch("paper_validation.run_historical_paper_backtest", side_effect=fake_backtest):
            result = run_walk_forward_paper_validation(
                make_rows(1950), warmup_bars=450,
                out_of_sample_bars=500, holdout_bars=500,
            )

        self.assertEqual(result["status"], "COMPLETED")
        self.assertEqual(result["walk_forward_window_count"], 2)
        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[0][1]["trade_start_timestamp"], 450 * 60_000)
        self.assertEqual(calls[1][1]["trade_start_timestamp"], 950 * 60_000)
        self.assertEqual(calls[2][1]["trade_start_timestamp"], 1450 * 60_000)
        self.assertEqual(calls[0][0][0]["timestamp"], 0)
        self.assertEqual(result["frozen_holdout"]["start_timestamp"], 1450 * 60_000)
        self.assertFalse(result["parameter_fitting_performed"])

    def test_rejects_insufficient_history_and_bad_window_sizes(self):
        result = run_walk_forward_paper_validation(make_rows(1000))
        self.assertEqual(result["status"], "REJECTED")
        self.assertEqual(result["reason"], "insufficient_history_for_warmup_oos_and_holdout")

        result = run_walk_forward_paper_validation(
            make_rows(1500), warmup_bars=449,
        )
        self.assertEqual(result["status"], "REJECTED")
        self.assertEqual(result["reason"], "invalid_window_configuration")

    def test_rejects_boolean_or_noninteger_window_configuration(self):
        for value in (True, 450.5, "450"):
            result = run_walk_forward_paper_validation(
                make_rows(1500), warmup_bars=value,
            )
            self.assertEqual(result["status"], "REJECTED")
            self.assertEqual(result["reason"], "invalid_window_configuration")


if __name__ == "__main__":
    unittest.main()
