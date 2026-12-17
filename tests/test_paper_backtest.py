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
        self.assertLessEqual(trade["notional"] + trade["entry_fee"], 500.0)

    def test_walk_forward_windows_and_final_holdout_are_chronological_and_disjoint(self):
        import paper_backtest

        self.assertTrue(
            hasattr(paper_backtest, "walk_forward_report"),
            "PAPER engine must expose chronological walk-forward and holdout reports.",
        )
        candles_5m = [
            [i * 300_000, 100.0, 101.0, 99.0, 100.0, 10.0]
            for i in range(30)
        ]
        report = paper_backtest.walk_forward_report(
            candles_5m, [], [], periods=5, holdout_fraction=0.20,
            analyzer=lambda *_: {"signal": "HOLD"},
        )

        windows = report["development_windows"]
        holdout = report["final_holdout"]
        self.assertEqual(len(windows), 5)
        self.assertEqual(windows[0]["start_index"], 0)
        self.assertEqual(windows[-1]["end_index"], 24)
        self.assertEqual(holdout["start_index"], 24)
        self.assertEqual(holdout["end_index"], 30)
        self.assertTrue(report["holdout_is_separate"])
        self.assertTrue(all(
            windows[i]["end_index"] == windows[i + 1]["start_index"]
            for i in range(len(windows) - 1)
        ))

    def test_history_fetch_excludes_the_currently_open_candle(self):
        import paper_backtest
        from unittest.mock import Mock, patch

        self.assertTrue(
            hasattr(paper_backtest, "fetch_history"),
            "PAPER replay needs a public-history loader for reproducible Binance.US tests.",
        )
        now_ms = 86_400_000
        rows = [
            [0, "100", "101", "99", "100", "10"],
            [86_100_000, "100", "101", "99", "100", "10"],
            [86_400_000, "100", "101", "99", "100", "10"],
        ]
        response = Mock()
        response.json.return_value = rows
        response.raise_for_status.return_value = None
        with patch("paper_backtest.time.time", return_value=now_ms / 1000):
            with patch("paper_backtest.requests.get", return_value=response) as get:
                result = paper_backtest.fetch_history("5m", days=1)

        self.assertEqual([row[0] for row in result], [0, 86_100_000])
        self.assertEqual(get.call_args.kwargs["params"]["interval"], "5m")
        self.assertEqual(get.call_args.kwargs["params"]["symbol"], "BTCUSD")

    def test_completed_higher_timeframe_count_uses_inclusive_close_boundary(self):
        import paper_backtest
        self.assertTrue(
            hasattr(paper_backtest, "_completed_count"),
            "Historical replay should index higher-timeframe closes instead of rescanning every bar.",
        )
        opens = [0, 900_000, 1_800_000]
        self.assertEqual(paper_backtest._completed_count(opens, 900_000, 899_999), 0)
        self.assertEqual(paper_backtest._completed_count(opens, 900_000, 900_000), 1)
        self.assertEqual(paper_backtest._completed_count(opens, 900_000, 1_800_000), 2)

    def test_strategy_context_is_bounded_to_required_lookbacks(self):
        from paper_backtest import FIVE_MINUTES_MS, FIFTEEN_MINUTES_MS, ONE_DAY_MS

        candles_5m = [
            [100 * ONE_DAY_MS + i * FIVE_MINUTES_MS, 100, 101, 99, 100, 10]
            for i in range(300)
        ]
        candles_15m = [
            [i * FIFTEEN_MINUTES_MS, 100, 101, 99, 100, 10]
            for i in range(12000)
        ]
        candles_1d = [
            [i * ONE_DAY_MS, 100, 101, 99, 100, 10]
            for i in range(120)
        ]
        observed = []

        def analyzer(closed_5m, closed_15m, closed_1d):
            observed.append((len(closed_5m), len(closed_15m), len(closed_1d)))
            return {"signal": "HOLD"}

        run_backtest(
            candles_5m, candles_15m, candles_1d,
            analyzer=analyzer, start_index=298, end_index=300,
        )

        self.assertEqual(len(observed), 1)
        self.assertLessEqual(observed[0][0], 288)
        self.assertLessEqual(observed[0][1], 96)
        self.assertLessEqual(observed[0][2], 100)
    def test_analyzer_receives_only_required_rolling_context_windows(self):
        start_ms = 200 * 86_400_000
        candles_5m = [
            [start_ms + i * 300_000, 100.0, 101.0, 99.0, 100.0, 10.0]
            for i in range(400)
        ]
        candles_15m = [
            [start_ms - (200 - i) * 900_000, 100.0, 101.0, 99.0, 100.0, 30.0]
            for i in range(200)
        ]
        candles_1d = [
            [start_ms - (120 - i) * 86_400_000, 100.0, 101.0, 99.0, 100.0, 1000.0]
            for i in range(120)
        ]
        observed = []

        def analyzer(closed_5m, closed_15m, closed_1d):
            observed.append((len(closed_5m), len(closed_15m), len(closed_1d)))
            return {"signal": "HOLD"}

        run_backtest(
            candles_5m, candles_15m, candles_1d,
            analyzer=analyzer, start_index=350, end_index=352,
        )
        self.assertEqual(observed[0], (288, 96, 100))


    def test_drawdown_includes_adverse_intrabar_mark_to_market(self):
        candles_5m = make_bars([
            (100, 101, 99, 100, 10),
            (100, 102, 90, 100, 10),
            (100, 102, 99, 100, 10),
        ])

        def analyzer(closed_5m, closed_15m, closed_1d):
            if len(closed_5m) == 1:
                return {
                    "signal": "BUY", "entry_price": 100.0,
                    "stop_price": 80.0, "target_price": 130.0,
                }
            return {"signal": "HOLD"}

        result = run_backtest(
            candles_5m, [], [], fee_rate=0.0002, slippage=0.0005,
            initial_capital=1000.0, position_fraction=0.5, analyzer=analyzer,
        )

        realized_loss = max(0.0, -result["net_pnl_usd"])
        self.assertGreater(result["max_drawdown_usd"], realized_loss + 20.0)
        self.assertGreater(result["max_drawdown_percent"], 2.0)
        self.assertIn("mark-to-market", result["drawdown_basis"])

    def test_summary_reports_net_performance_and_exit_reasons_by_setup(self):
        from paper_backtest import _summary

        trades = [
            {"setup_type": "SWEEP_VALUE_RECLAIM", "net_pnl": 10.0,
             "entry_fee": 0.2, "exit_fee": 0.2, "exit_reason": "TARGET"},
            {"setup_type": "SWEEP_VALUE_RECLAIM", "net_pnl": -5.0,
             "entry_fee": 0.2, "exit_fee": 0.2, "exit_reason": "STOP"},
            {"setup_type": "BOS_PULLBACK", "net_pnl": -3.0,
             "entry_fee": 0.1, "exit_fee": 0.1, "exit_reason": "STOP_GAP"},
        ]

        summary = _summary(trades, 1000.0, 1002.0)
        breakdown = summary["setup_breakdown"]

        self.assertEqual(breakdown["SWEEP_VALUE_RECLAIM"]["trades"], 2)
        self.assertAlmostEqual(breakdown["SWEEP_VALUE_RECLAIM"]["net_pnl_usd"], 5.0)
        self.assertAlmostEqual(breakdown["SWEEP_VALUE_RECLAIM"]["profit_factor"], 2.0)
        self.assertEqual(breakdown["SWEEP_VALUE_RECLAIM"]["exit_reasons"],
                         {"TARGET": 1, "STOP": 1})
        self.assertEqual(breakdown["BOS_PULLBACK"]["trades"], 1)
        self.assertAlmostEqual(breakdown["BOS_PULLBACK"]["profit_factor"], 0.0)


    def test_next_open_gap_above_target_or_below_stop_cancels_entry_without_same_bar_reentry(self):
        for gap_open in (121.0, 90.0):
            with self.subTest(gap_open=gap_open):
                candles_5m = make_bars([
                    (100, 101, 99, 100, 10),
                    (gap_open, gap_open + 1, gap_open - 1, gap_open, 10),
                    (100, 101, 99, 100, 10),
                    (100, 101, 99, 100, 10),
                ])
                observed_lengths = []

                def analyzer(closed_5m, closed_15m, closed_1d):
                    observed_lengths.append(len(closed_5m))
                    if len(closed_5m) == 1:
                        return {
                            "signal": "BUY", "entry_price": 100.0,
                            "stop_price": 95.0, "target_price": 120.0,
                        }
                    return {"signal": "HOLD"}

                result = run_backtest(
                    candles_5m, [], [], fee_rate=0.0002,
                    slippage=0.0, initial_capital=1000.0,
                    position_fraction=0.5, analyzer=analyzer,
                )

                self.assertEqual(result["trades"], 0)
                self.assertEqual(result["trade_log"], [])
                # Candle 1 is skipped after cancellation; analysis resumes at candle 2.
                self.assertEqual(observed_lengths, [1, 3])



    def test_walk_forward_excludes_warmup_from_evaluation_but_uses_it_as_context(self):
        import paper_backtest

        candles_5m = [
            [i * 300_000, 100.0, 101.0, 99.0, 100.0, 10.0]
            for i in range(40)
        ]
        observed_first_context = []

        def analyzer(closed_5m, closed_15m, closed_1d):
            if not observed_first_context:
                observed_first_context.append(len(closed_5m))
            return {"signal": "HOLD"}

        report = paper_backtest.walk_forward_report(
            candles_5m, [], [], periods=3, holdout_fraction=0.20,
            analyzer=analyzer, evaluation_start_index=10,
        )

        windows = report["development_windows"]
        holdout = report["final_holdout"]
        self.assertEqual(
            [(w["start_index"], w["end_index"]) for w in windows],
            [(10, 18), (18, 26), (26, 34)],
        )
        self.assertEqual((holdout["start_index"], holdout["end_index"]), (34, 40))
        self.assertEqual(observed_first_context, [11])
        self.assertTrue(report["holdout_is_separate"])



    def test_walk_forward_warmup_context_does_not_shift_holdout_or_count_trades(self):
        import paper_backtest

        candles_5m = [
            [i * 300_000, 100.0, 101.0, 99.0, 100.0, 10.0]
            for i in range(40)
        ]
        observed_first_context = []

        def analyzer(closed_5m, closed_15m, closed_1d):
            if not observed_first_context:
                observed_first_context.append(len(closed_5m))
            return {"signal": "HOLD"}

        report = paper_backtest.walk_forward_report(
            candles_5m, [], [], periods=3, holdout_fraction=0.20,
            analyzer=analyzer, evaluation_start_index=10,
        )

        self.assertEqual(
            [(w["start_index"], w["end_index"]) for w in report["development_windows"]],
            [(10, 18), (18, 26), (26, 34)],
        )
        self.assertEqual(
            (report["final_holdout"]["start_index"], report["final_holdout"]["end_index"]),
            (34, 40),
        )
        self.assertEqual(observed_first_context, [11])




    def test_multi_timeframe_fetch_adds_60_day_warmup_to_all_intervals(self):
        import paper_backtest
        from unittest.mock import patch

        with patch("paper_backtest.fetch_history", side_effect=lambda interval, days, symbol: [
            interval, days, symbol
        ]) as fetch:
            result = paper_backtest.fetch_multi_timeframe_history(
                180, "BTCUSD", warmup_days=60
            )

        self.assertEqual(result["5m"], ["5m", 240, "BTCUSD"])
        self.assertEqual(result["15m"], ["15m", 240, "BTCUSD"])
        self.assertEqual(result["1d"], ["1d", 240, "BTCUSD"])
        self.assertEqual(fetch.call_count, 3)

    def test_multi_timeframe_fetch_rejects_less_than_51_daily_warmup_bars(self):
        import paper_backtest

        with self.assertRaisesRegex(ValueError, "at least 51"):
            paper_backtest.fetch_multi_timeframe_history(180, warmup_days=50)


if __name__ == "__main__":
    unittest.main()
