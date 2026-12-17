import unittest

from paper_backtest import run_backtest


def make_bars(rows, interval_ms=300_000):
    return [
        [i * interval_ms, float(op), float(hi), float(lo), float(close), float(volume)]
        for i, (op, hi, lo, close, volume) in enumerate(rows)
    ]


class MultiTimeframePaperBacktestTests(unittest.TestCase):
    def test_uses_only_closed_context_bars_and_fills_on_next_5m_open(self):
        candles_5m = make_bars([
            (100, 101, 99, 100, 10),
            (110, 111, 109, 110, 10),
            (112, 114, 111, 113, 10),
            (114, 116, 113, 115, 10),
        ])
        candles_15m = make_bars([
            (100, 102, 99, 101, 30),
            (101, 103, 100, 102, 30),
        ], interval_ms=900_000)
        candles_1d = make_bars([
            (100, 120, 90, 110, 1000),
        ], interval_ms=86_400_000)
        observed = []

        def analyzer(closed_5m, closed_15m, closed_1d):
            observed.append((len(closed_5m), len(closed_15m), len(closed_1d)))
            if len(closed_5m) == 1:
                return {
                    "signal": "BUY", "entry_price": 100.0,
                    "stop_price": 95.0, "target_price": 120.0,
                }
            return {"signal": "HOLD"}

        result = run_backtest(
            candles_5m, candles_15m, candles_1d,
            fee_rate=0.0002, slippage=0.0005,
            initial_capital=1000.0, position_fraction=0.5,
            analyzer=analyzer,
        )

        self.assertEqual(observed[0], (1, 0, 0))
        self.assertEqual(result["trades"], 1)
        trade = result["trade_log"][0]
        self.assertAlmostEqual(trade["entry_price"], 110.0 * 1.0005)
        self.assertEqual(trade["entry_time_ms"], 300_000)
        self.assertEqual(trade["exit_reason"], "END_OF_WINDOW")

    def test_stop_wins_same_bar_ambiguity_and_net_pnl_includes_fees(self):
        candles_5m = make_bars([
            (100, 101, 99, 100, 10),
            (100, 112, 94, 105, 20),
        ])
        observed = []

        def analyzer(closed_5m, closed_15m, closed_1d):
            observed.append(len(closed_5m))
            if len(closed_5m) == 1:
                return {
                    "signal": "BUY", "entry_price": 100.0,
                    "stop_price": 95.0, "target_price": 110.0,
                }
            return {"signal": "HOLD"}

        result = run_backtest(
            candles_5m, [], [], fee_rate=0.001,
            slippage=0.001, initial_capital=1000.0,
            position_fraction=0.5, analyzer=analyzer,
        )

        self.assertEqual(result["trades"], 1)
        trade = result["trade_log"][0]
        self.assertEqual(trade["exit_reason"], "BOTH_TOUCHED_STOP_FIRST")
        self.assertAlmostEqual(trade["entry_price"], 100.0 * 1.001)
        self.assertAlmostEqual(trade["exit_price"], 95.0 * 0.999)
        expected_net = (
            (trade["exit_price"] - trade["entry_price"]) * trade["quantity"]
            - trade["entry_fee"] - trade["exit_fee"]
        )
        self.assertAlmostEqual(trade["net_pnl"], expected_net)
        self.assertGreater(result["fees_usd"], 0)
        self.assertLess(result["net_pnl_usd"], 0)


if __name__ == "__main__":
    unittest.main()
