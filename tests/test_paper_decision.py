import unittest

from paper_decision import evaluate_paper_intent


def rows(count=25):
    return [[i * 3600000, 100 + i, 101 + i, 99 + i, 100 + i, 100]
            for i in range(count)]


class PaperDecisionTests(unittest.TestCase):
    def test_no_position_without_explicit_entry_authorization_holds(self):
        result = evaluate_paper_intent(rows(), has_position=False)
        self.assertEqual(result["intent"], "HOLD")
        self.assertFalse(result["execution_allowed"])

    def test_buy_requires_explicit_entry_authorization(self):
        result = evaluate_paper_intent(
            rows(), has_position=False, entry_authorized=True
        )
        self.assertEqual(result["intent"], "BUY")
        self.assertTrue(result["execution_allowed"])

    def test_position_with_insufficient_history_holds(self):
        result = evaluate_paper_intent(
            rows(10), has_position=True
        )
        self.assertEqual(result["intent"], "HOLD")
        self.assertFalse(result["execution_allowed"])

    def test_position_ordinary_pullback_holds(self):
        candles = rows(25) + [
            [25 * 3600000, 124, 125, 121, 122, 100],
            [26 * 3600000, 122, 123, 119, 120, 100],
            [27 * 3600000, 120, 121, 117, 118, 100],
        ]
        result = evaluate_paper_intent(candles, has_position=True)
        self.assertEqual(result["intent"], "HOLD")
        self.assertFalse(result["execution_allowed"])


    def test_valid_neo_wilder_buy_analysis_authorizes_paper_buy(self):
        analysis = {
            "signal": "BUY",
            "reason": "3/4 grupos independentes e reversão confirmada.",
            "entry_price": 100.0,
            "stop_price": 95.0,
            "target_price": 110.0,
            "setup_type": "SWEEP_VALUE_RECLAIM",
            "reward_risk": 2.0,
            "confluence_score": 3,
            "required_confluences": 3,
        }
        result = evaluate_paper_intent(
            rows(), has_position=False, entry_analysis=analysis
        )
        self.assertEqual(result["intent"], "BUY")
        self.assertTrue(result["execution_allowed"])
        self.assertEqual(result["source"], "neo_wilder_entry_analysis")
        self.assertEqual(result["entry"]["stop_price"], 95.0)

    def test_invalid_neo_wilder_buy_levels_hold(self):
        result = evaluate_paper_intent(
            rows(), has_position=False,
            entry_analysis={"signal": "BUY", "entry_price": 100, "stop_price": 105, "target_price": 110},
        )
        self.assertEqual(result["intent"], "HOLD")
        self.assertFalse(result["execution_allowed"])

    def test_sell_runner_has_priority_over_entry_analysis(self):
        result = evaluate_paper_intent(
            rows(10), has_position=True,
            entry_analysis={"signal": "BUY", "entry_price": 100, "stop_price": 95, "target_price": 110},
        )
        self.assertEqual(result["intent"], "HOLD")
        self.assertFalse(result["execution_allowed"])


if __name__ == "__main__":
    unittest.main()
