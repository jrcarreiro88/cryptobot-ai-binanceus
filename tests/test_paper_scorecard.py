import unittest

from paper_scorecard import evaluate_paper_scorecard


def block(count=25, pf=1.2, realized=5.0, net=4.0, dd=10.0, status="OK"):
    return {
        "closed_entry_lot_count": count,
        "closed_entry_lot_profit_factor": pf,
        "closed_entry_lot_net_pnl_usd": realized,
        "net_pnl_usd": net,
        "max_drawdown_pct": dd,
        "realized_metrics_status": status,
    }


class PaperScorecardTests(unittest.TestCase):
    def score(self, wf=None, holdout=None, **kwargs):
        windows = [{"window": i + 1, "result": item} for i, item in enumerate(wf or [block()])]
        return evaluate_paper_scorecard(
            windows, {"result": holdout or block()}, **kwargs
        )

    def test_all_blocks_must_pass_before_paper_forward(self):
        result = self.score(wf=[block(), block()], holdout=block())
        self.assertEqual(result["status"], "APPROVED_FOR_PAPER_FORWARD")
        self.assertFalse(result["live_trading_authorized"])

    def test_one_insufficient_closed_entry_lot_blocks_entire_scorecard(self):
        result = self.score(wf=[block(), block(count=19)], holdout=block())
        self.assertEqual(result["status"], "INSUFFICIENT_SAMPLE")

    def test_rejection_takes_precedence_over_insufficient_sample(self):
        result = self.score(
            wf=[block(count=19), block(pf=0.9)],
            holdout=block(),
        )
        self.assertEqual(result["status"], "REJECTED")
        self.assertEqual(result["blocks"][0]["status"], "INSUFFICIENT_SAMPLE")
        self.assertEqual(result["blocks"][1]["status"], "REJECTED")

    def test_holdout_failure_rejects_even_when_walk_forward_passes(self):
        result = self.score(wf=[block(), block()], holdout=block(pf=0.99))
        self.assertEqual(result["status"], "REJECTED")
        self.assertEqual(result["blocks"][-1]["reason"], ["profit_factor_below_threshold"])

    def test_infinite_pf_does_not_bypass_closed_lot_sample_requirement(self):
        result = self.score(wf=[block(count=1, pf=float("inf"))], holdout=block())
        self.assertEqual(result["status"], "INSUFFICIENT_SAMPLE")

    def test_missing_metrics_and_bad_configuration_fail_closed(self):
        result = self.score(wf=[block(status="UNAVAILABLE")])
        self.assertEqual(result["status"], "REJECTED")
        result = self.score(min_realized_trades=True)
        self.assertEqual(result["reason"], "invalid_scorecard_configuration")

    def test_drawdown_and_nonpositive_pnl_are_rejected(self):
        self.assertEqual(self.score(wf=[block(dd=25.1)])["status"], "REJECTED")
        self.assertEqual(self.score(wf=[block(realized=0.0)])["status"], "REJECTED")


if __name__ == "__main__":
    unittest.main()
