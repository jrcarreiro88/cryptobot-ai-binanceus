import unittest

from paper_backtest import _aggregate, _valid_1m


def row(ts, price=100.0):
    return {"timestamp": ts, "open": price, "high": price + 1,
            "low": price - 1, "close": price + 0.5, "volume": 2.0}


class PaperBacktestDataTests(unittest.TestCase):
    def test_rejects_nonchronological_and_duplicate_timestamps(self):
        self.assertFalse(_valid_1m([row(0), row(120_000), row(60_000)]))
        self.assertFalse(_valid_1m([row(0), row(0)]))

    def test_aggregates_only_complete_aligned_bars(self):
        rows = [row(i * 60_000, 100 + i) for i in range(5)]
        bars = _aggregate(rows, 5)
        self.assertEqual(len(bars), 1)
        self.assertEqual(bars[0]["timestamp"], 0)
        self.assertEqual(bars[0]["open"], 100.0)
        self.assertEqual(bars[0]["close"], 104.5)
        self.assertEqual(bars[0]["volume"], 10.0)

    def test_does_not_aggregate_incomplete_or_gapped_bars(self):
        incomplete = [row(i * 60_000) for i in range(4)]
        gapped = [row(i * 60_000) for i in (0, 1, 2, 4, 5)]
        self.assertEqual(_aggregate(incomplete, 5), [])
        self.assertEqual(_aggregate(gapped, 5), [])


if __name__ == "__main__":
    unittest.main()
