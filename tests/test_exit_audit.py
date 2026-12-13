"""Focused tests for the research-only guarded exit audit."""
import unittest

from backtest_intraday import EXIT_VARIANTS, INTERVALS, _mfe_telemetry


class GuardedExitAuditTests(unittest.TestCase):
    def test_exit_geometry_matches_approved_matrix(self):
        self.assertEqual(EXIT_VARIANTS["Baseline"], {
            "stop_atr": 0.5, "target_atr": 1.0, "breakeven_atr": 0.5,
        })
        self.assertEqual(EXIT_VARIANTS["Exit A"], {
            "stop_atr": 1.0, "target_atr": 2.0, "breakeven_atr": None,
        })
        self.assertEqual(EXIT_VARIANTS["Exit B"], {
            "stop_atr": 1.2, "target_atr": 2.5, "breakeven_atr": None,
        })
        self.assertEqual(EXIT_VARIANTS["Exit C"], {
            "stop_atr": 1.5, "target_atr": 3.0, "breakeven_atr": None,
        })

    def test_one_hour_interval_is_supported(self):
        self.assertEqual(INTERVALS["1h"], 3_600_000)

    def test_mfe_funnel_uses_completed_trades_as_denominator(self):
        trades = [
            {"mfe_reached_05": True, "mfe_reached_10": True,
             "mfe_reached_20": True, "mfe_reached_30": False,
             "reached_05_then_failed": True, "mfe_atr": 2.2},
            {"mfe_reached_05": True, "mfe_reached_10": False,
             "mfe_reached_20": False, "mfe_reached_30": False,
             "reached_05_then_failed": False, "mfe_atr": 0.7},
        ]
        report = _mfe_telemetry(trades)
        self.assertEqual(report["completed_trades_denominator"], 2)
        self.assertEqual(report["reached_05_atr"]["percent"], 100.0)
        self.assertEqual(report["reached_10_atr"]["percent"], 50.0)
        self.assertEqual(report["reached_20_atr"]["percent"], 50.0)
        self.assertEqual(report["reached_30_atr"]["percent"], 0.0)
        self.assertEqual(report["reached_05_then_failed"]["percent"], 50.0)
        self.assertAlmostEqual(report["mfe_atr_mean"], 1.45)


if __name__ == "__main__":
    unittest.main()
