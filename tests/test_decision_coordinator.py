import unittest

from decision_coordinator import coordinate_decision


def buy(action="BUY", execution_allowed=False, probability=None):
    return {"action": action, "execution_allowed": execution_allowed, "probability": probability, "evidence": ["buy_evidence"]}


def sell(action="SELL", quantity=0.01, execution_allowed=False, short_allowed=False):
    return {"action": action, "sellable_btc": quantity, "execution_allowed": execution_allowed, "short_allowed": short_allowed, "evidence": ["sell_evidence"]}


def regime(name="TREND_UP"):
    return {
        "regime": name,
        "allow_buy_research": name == "TREND_UP",
        "allow_sell_research": name == "TREND_DOWN",
        "evidence": ["regime_evidence"],
    }


class DecisionCoordinatorTests(unittest.TestCase):
    def test_buy_requires_uptrend_and_flat_inventory(self):
        out = coordinate_decision(buy(), sell("HOLD", 0), regime(), has_position=False, free_btc=0)
        self.assertEqual(out["action"], "BUY")
        self.assertFalse(out["execution_allowed"])

    def test_sell_requires_downtrend_and_free_btc(self):
        out = coordinate_decision(buy("HOLD"), sell(), regime("TREND_DOWN"), has_position=True, free_btc=0.01)
        self.assertEqual(out["action"], "SELL")
        self.assertEqual(out["sellable_btc"], 0.01)
        self.assertFalse(out["short_allowed"])

    def test_range_and_high_volatility_block_actions(self):
        for state in ("RANGE", "HIGH_VOLATILITY", "UNKNOWN"):
            out = coordinate_decision(buy(), sell(), regime(state), has_position=False, free_btc=0)
            self.assertEqual(out["action"], "HOLD")

    def test_conflicting_engines_hold(self):
        out = coordinate_decision(buy(), sell(), regime("TREND_UP"), has_position=False, free_btc=0)
        self.assertEqual(out["action"], "HOLD")
        self.assertEqual(out["reason"], "conflicting_buy_and_sell_signals")

    def test_buy_with_existing_position_holds(self):
        out = coordinate_decision(buy(), sell("HOLD", 0), regime(), has_position=True, free_btc=0)
        self.assertEqual(out["action"], "HOLD")

    def test_sell_without_inventory_holds(self):
        out = coordinate_decision(buy("HOLD"), sell(), regime("TREND_DOWN"), has_position=True, free_btc=0)
        self.assertEqual(out["action"], "HOLD")

    def test_sell_cannot_exceed_free_inventory(self):
        out = coordinate_decision(buy("HOLD"), sell(quantity=0.02), regime("TREND_DOWN"), has_position=True, free_btc=0.01)
        self.assertEqual(out["action"], "HOLD")

    def test_live_enabled_engine_output_is_rejected(self):
        out = coordinate_decision(buy(execution_allowed=True), sell("HOLD", 0), regime(), has_position=False, free_btc=0)
        self.assertEqual(out["action"], "HOLD")

    def test_invalid_market_state_fails_closed(self):
        out = coordinate_decision(buy(), sell(), {"regime": "SOME_OTHER_STATE"}, has_position=False, free_btc=0)
        self.assertEqual(out["action"], "HOLD")


if __name__ == "__main__":
    unittest.main()
