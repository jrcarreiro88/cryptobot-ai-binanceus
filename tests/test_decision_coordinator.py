import unittest

from decision_coordinator import coordinate_decision


def buy(action="BUY", execution_allowed=False, probability=None):
    return {"action": action, "execution_allowed": execution_allowed, "probability": probability, "evidence": ["buy_evidence"]}


def sell(action="SELL", quantity=0.01, execution_allowed=False, short_allowed=False, free_btc=0.01, evidence=None):
    return {
        "action": action,
        "sellable_btc": quantity,
        "free_btc": free_btc,
        "execution_allowed": execution_allowed,
        "short_allowed": short_allowed,
        "evidence": ["sell_evidence"] if evidence is None else evidence,
    }


def regime(name="TREND_UP"):
    return {
        "regime": name,
        "allow_buy_research": name == "TREND_UP",
        "allow_sell_research": name == "TREND_DOWN",
        "execution_allowed": False,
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

    def test_high_volatility_allows_confirmed_sell_only_for_existing_inventory(self):
        out = coordinate_decision(
            buy("HOLD"),
            sell(quantity=0.01),
            regime("HIGH_VOLATILITY"),
            has_position=True,
            free_btc=0.01,
        )
        self.assertEqual(out["action"], "SELL")
        self.assertEqual(out["reason"], "high_volatility_risk_reduction_sell")
        self.assertFalse(out["execution_allowed"])

    def test_high_volatility_never_allows_buy(self):
        out = coordinate_decision(
            buy(),
            sell("HOLD", 0),
            regime("HIGH_VOLATILITY"),
            has_position=False,
            free_btc=0,
        )
        self.assertEqual(out["action"], "HOLD")
        self.assertEqual(out["reason"], "regime_does_not_confirm_buy")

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

    def test_sell_quantity_cannot_exceed_engine_reported_free_btc(self):
        out = coordinate_decision(
            buy("HOLD"),
            sell(quantity=0.01, free_btc=0.005),
            regime("HIGH_VOLATILITY"),
            has_position=True,
            free_btc=0.01,
        )
        self.assertEqual(out["action"], "HOLD")
        self.assertEqual(out["reason"], "sell_engine_inventory_or_safety_check_failed")

    def test_sell_requires_bearish_evidence(self):
        out = coordinate_decision(
            buy("HOLD"),
            sell(evidence=[]),
            regime("TREND_DOWN"),
            has_position=True,
            free_btc=0.01,
        )
        self.assertEqual(out["action"], "HOLD")
        self.assertEqual(out["reason"], "sell_engine_inventory_or_safety_check_failed")

    def test_live_enabled_engine_output_is_rejected(self):
        out = coordinate_decision(buy(execution_allowed=True), sell("HOLD", 0), regime(), has_position=False, free_btc=0)
        self.assertEqual(out["action"], "HOLD")

    def test_invalid_market_state_fails_closed(self):
        out = coordinate_decision(buy(), sell(), {"regime": "SOME_OTHER_STATE"}, has_position=False, free_btc=0)
        self.assertEqual(out["action"], "HOLD")

    def test_nan_and_infinite_inventory_fail_closed(self):
        for amount in (float("nan"), float("inf"), float("-inf")):
            out = coordinate_decision(buy(), sell("HOLD", 0), regime(), has_position=False, free_btc=amount)
            self.assertEqual(out["action"], "HOLD")
            self.assertEqual(out["reason"], "invalid_free_btc")

    def test_zero_or_nonfinite_sell_quantity_fails_closed(self):
        for amount in (0, float("nan"), float("inf")):
            out = coordinate_decision(buy("HOLD"), sell(quantity=amount), regime("TREND_DOWN"), has_position=True, free_btc=0.01)
            self.assertEqual(out["action"], "HOLD")

    def test_malformed_evidence_fails_closed(self):
        payload = buy()
        payload["evidence"] = "not-a-list"
        out = coordinate_decision(payload, sell("HOLD", 0), regime(), has_position=False, free_btc=0)
        self.assertEqual(out["action"], "HOLD")

    def test_regime_must_be_research_only(self):
        payload = regime()
        payload["execution_allowed"] = True
        out = coordinate_decision(buy(), sell("HOLD", 0), payload, has_position=False, free_btc=0)
        self.assertEqual(out["action"], "HOLD")

    def test_boolean_inventory_is_rejected(self):
        for amount in (True, False):
            out = coordinate_decision(buy(), sell("HOLD", 0), regime(), has_position=False, free_btc=amount)
            self.assertEqual(out["action"], "HOLD")
            self.assertEqual(out["reason"], "invalid_free_btc")

    def test_boolean_sell_quantity_is_rejected(self):
        out = coordinate_decision(buy("HOLD"), sell(quantity=True), regime("TREND_DOWN"), has_position=True, free_btc=0.01)
        self.assertEqual(out["action"], "HOLD")
        self.assertEqual(out["reason"], "sell_engine_inventory_or_safety_check_failed")

    def test_non_boolean_regime_permission_is_rejected(self):
        for field in ("allow_buy_research", "allow_sell_research"):
            payload = regime("TREND_UP" if field == "allow_buy_research" else "TREND_DOWN")
            payload[field] = "false"
            out = coordinate_decision(
                buy() if field == "allow_buy_research" else buy("HOLD"),
                sell("HOLD", 0) if field == "allow_buy_research" else sell(),
                payload,
                has_position=False if field == "allow_buy_research" else True,
                free_btc=0 if field == "allow_buy_research" else 0.01,
            )
            self.assertEqual(out["action"], "HOLD")
            self.assertIn("regime", out)


    def test_unhashable_engine_actions_fail_closed_without_exception(self):
        for malformed in ([], {}, ["BUY"], {"action": "BUY"}):
            with self.subTest(malformed=malformed):
                out = coordinate_decision(
                    buy(malformed), sell("HOLD", 0), regime(),
                    has_position=False, free_btc=0,
                )
                self.assertEqual(out["action"], "HOLD")
                self.assertEqual(out["reason"], "invalid_engine_action")

        for malformed in ([], {}, ["SELL"], {"action": "SELL"}):
            with self.subTest(malformed=malformed):
                out = coordinate_decision(
                    buy("HOLD"), sell(malformed, 0), regime("TREND_DOWN"),
                    has_position=True, free_btc=0.01,
                )
                self.assertEqual(out["action"], "HOLD")
                self.assertEqual(out["reason"], "invalid_engine_action")

    def test_unhashable_market_regimes_fail_closed_without_exception(self):
        for malformed in ([], {}, ["TREND_UP"], {"regime": "TREND_UP"}, None, 1):
            with self.subTest(malformed=malformed):
                payload = regime()
                payload["regime"] = malformed
                out = coordinate_decision(
                    buy(), sell("HOLD", 0), payload,
                    has_position=False, free_btc=0,
                )
                self.assertEqual(out["action"], "HOLD")
                self.assertEqual(out["reason"], "unknown_market_regime")


if __name__ == "__main__":
    unittest.main()
