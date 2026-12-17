import unittest
from unittest.mock import patch

from paper_backtest import _aggregate, _valid_1m, _IncrementalAggregator, run_historical_paper_backtest


def row(ts, price=100.0):
    return {"timestamp": ts, "open": price, "high": price + 1,
            "low": price - 1, "close": price + 0.5, "volume": 2.0}


class PaperBacktestDataTests(unittest.TestCase):
    def test_rejects_nonchronological_and_duplicate_timestamps(self):
        self.assertFalse(_valid_1m([row(0), row(120_000), row(60_000)]))
        self.assertFalse(_valid_1m([row(0), row(0)]))

    def test_rejects_boolean_ohlcv_values_instead_of_coercing_to_float(self):
        for field in ("open", "high", "low", "close", "volume"):
            rows = [row(0), row(60_000)]
            rows[1][field] = True
            self.assertFalse(_valid_1m(rows), field)

    def test_aggregates_only_complete_aligned_bars(self):
        rows = [row(i * 60_000, 100 + i) for i in range(5)]
        bars = _aggregate(rows, 5)
        self.assertEqual(len(bars), 1)
        self.assertEqual(bars[0]["timestamp"], 0)
        self.assertEqual(bars[0]["open"], 100.0)
        self.assertEqual(bars[0]["close"], 104.5)
        self.assertEqual(bars[0]["volume"], 10.0)

    def test_equity_curve_marks_intraminute_decision_gaps_for_drawdown(self):
        rows = []
        for i in range(460):
            price = 200.0 if i == 450 else 100.0
            rows.append(row(i * 60_000, price))
        with patch("paper_backtest.run_paper_step", return_value={"status": "NO_TRADE"}):
            result = run_historical_paper_backtest(
                rows, initial_usd=0.0, initial_btc=1.0,
                fee_rate=0.0002, slippage_rate=0.0005,
            )
        self.assertEqual(result["status"], "COMPLETED")
        self.assertEqual(len(result["equity_curve"]), len(rows))
        self.assertGreaterEqual(result["max_drawdown_pct"], 49.0)
        self.assertEqual(result["equity_curve"][451]["equity_usd"], 100.0)
    def test_warmup_period_builds_context_without_allowing_early_decisions(self):
        rows = [row(i * 60_000) for i in range(520)]
        decision_timestamps = []

        def record_step(**kwargs):
            decision_timestamps.append(kwargs["execution_timestamp"])
            return {"status": "NO_TRADE"}

        start = 450 * 60_000
        with patch("paper_backtest.run_paper_step", side_effect=record_step):
            result = run_historical_paper_backtest(
                rows, trade_start_timestamp=start,
            )
        self.assertEqual(result["status"], "COMPLETED")
        self.assertTrue(decision_timestamps)
        self.assertGreaterEqual(min(decision_timestamps), start)

    def test_oos_equity_and_drawdown_exclude_warmup_price_movement(self):
        rows = [row(i * 60_000, 100.0 if i < 450 else 200.0) for i in range(480)]
        start = 450 * 60_000
        with patch("paper_backtest.run_paper_step", return_value={"status": "NO_TRADE"}):
            result = run_historical_paper_backtest(
                rows, initial_usd=100.0, initial_btc=1.0,
                trade_start_timestamp=start,
            )
        self.assertEqual(result["status"], "COMPLETED")
        self.assertEqual(result["initial_equity_usd"], 300.0)
        self.assertEqual(result["final_equity_usd"], 300.5)
        self.assertEqual(result["net_pnl_usd"], 0.5)
        self.assertEqual(result["max_drawdown_pct"], 0.0)
        self.assertTrue(all(point["timestamp"] >= start for point in result["equity_curve"]))

    def test_invalid_trade_start_timestamp_is_rejected(self):
        rows = [row(i * 60_000) for i in range(10)]
        for value in (True, -1, 1.5, "60000", rows[-1]["timestamp"] + 120_000):
            result = run_historical_paper_backtest(
                rows, trade_start_timestamp=value,
            )
            self.assertEqual(result["status"], "REJECTED")
            self.assertEqual(result["reason"], "invalid_trade_start_timestamp")

    def test_incremental_aggregation_matches_batch_aggregation(self):
        rows = [row(i * 60_000, 100 + i) for i in range(45)]
        incremental = _IncrementalAggregator(5)
        actual = []
        for item in rows:
            actual = incremental.update(item)
        self.assertEqual(actual, _aggregate(rows, 5))

    def test_incremental_aggregation_discards_incomplete_gapped_bucket(self):
        rows = [row(i * 60_000) for i in (0, 1, 2, 4, 5, 6, 7, 8, 9)]
        incremental = _IncrementalAggregator(5)
        actual = []
        for item in rows:
            actual = incremental.update(item)
        self.assertEqual(actual, _aggregate(rows, 5))
        # The first UTC bucket has a gap and is rejected; the next bucket
        # contains five consecutive minutes and must remain valid.
        self.assertEqual(len(actual), 1)
        self.assertEqual(actual[0]["timestamp"], 300_000)
    def test_incremental_aggregation_matches_batch_across_random_gaps_and_boundaries(self):
        import random

        rng = random.Random(8675309)
        timestamps = []
        current = 0
        for _ in range(900):
            timestamps.append(current * 60_000)
            current += 1 + (1 if rng.random() < 0.035 else 0)

        rows = [row(ts, 90.0 + index * 0.01) for index, ts in enumerate(timestamps)]
        for minutes in (5, 15):
            incremental = _IncrementalAggregator(minutes)
            prefix = []
            for item in rows:
                prefix.append(item)
                actual = incremental.update(item)
                self.assertEqual(actual, _aggregate(prefix, minutes))

    def test_does_not_aggregate_incomplete_or_gapped_bars(self):
        incomplete = [row(i * 60_000) for i in range(4)]
        gapped = [row(i * 60_000) for i in (0, 1, 2, 4, 5)]
        self.assertEqual(_aggregate(incomplete, 5), [])
        self.assertEqual(_aggregate(gapped, 5), [])


if __name__ == "__main__":
    unittest.main()
