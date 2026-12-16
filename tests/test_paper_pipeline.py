import unittest
from unittest.mock import patch

from paper_engine import PaperEngine
from paper_pipeline import run_paper_step


BASE_TIMESTAMP = 1_700_000_000_000
FIVE_MINUTES_MS = 5 * 60_000
FIFTEEN_MINUTES_MS = 15 * 60_000


def candles(count, start=100.0, step=0.0, interval_ms=60_000):
    rows = []
    for i in range(count):
        close = start + i * step
        rows.append({
            "timestamp": BASE_TIMESTAMP + i * interval_ms,
            "open": close - 0.1,
            "high": close + 0.5,
            "low": close - 0.5,
            "close": close,
            "volume": 100.0,
        })
    return rows


class PaperPipelineTests(unittest.TestCase):
    def setUp(self):
        self.paper = PaperEngine(
            initial_usd=100.0, fee_rate=0.001, slippage_rate=0.002
        )
        self.execution_timestamp = BASE_TIMESTAMP + 40 * FIFTEEN_MINUTES_MS

    def test_range_regime_stays_hold_and_does_not_trade(self):
        result = run_paper_step(
            paper=self.paper,
            candles_5m=candles(30, interval_ms=FIVE_MINUTES_MS),
            candles_15m=candles(40, interval_ms=FIFTEEN_MINUTES_MS),
            next_1m_open=100.0,
            execution_timestamp=self.execution_timestamp,
            buy_quote_usd=20.0,
        )
        self.assertEqual(result["mode"], "PAPER")
        self.assertEqual(result["decision"]["action"], "HOLD")
        self.assertEqual(result["trade"]["status"], "NO_TRADE")
        self.assertEqual(self.paper.usd_balance, 100.0)
        self.assertEqual(self.paper.btc_balance, 0.0)
        self.assertEqual(len(self.paper.decision_history), 1)
        self.assertEqual(self.paper.decision_history[0]["decision_action"], "HOLD")
        self.assertEqual(self.paper.decision_history[0]["trade_status"], "NO_TRADE")

    def test_execution_must_follow_latest_closed_signal_candles(self):
        cases = (
            (candles(30, interval_ms=FIVE_MINUTES_MS),
             candles(40, interval_ms=FIFTEEN_MINUTES_MS),
             BASE_TIMESTAMP + 40 * FIFTEEN_MINUTES_MS - 1),
            (candles(30, interval_ms=FIVE_MINUTES_MS),
             candles(40, interval_ms=FIFTEEN_MINUTES_MS),
             BASE_TIMESTAMP + 39 * FIFTEEN_MINUTES_MS),
        )
        for five_minute, fifteen_minute, execution_timestamp in cases:
            with self.subTest(execution_timestamp=execution_timestamp):
                result = run_paper_step(
                    paper=self.paper,
                    candles_5m=five_minute,
                    candles_15m=fifteen_minute,
                    next_1m_open=100.0,
                    execution_timestamp=execution_timestamp,
                    buy_quote_usd=20.0,
                )
                self.assertEqual(result["status"], "REJECTED")
                self.assertEqual(result["reason"], "execution_not_after_closed_15m_data")
                self.assertEqual(self.paper.ledger, [])
                self.assertEqual(self.paper.decision_history, [])

    def test_execution_during_latest_5m_candle_is_rejected(self):
        execution_timestamp = BASE_TIMESTAMP + 30 * FIVE_MINUTES_MS - 1
        result = run_paper_step(
            paper=self.paper,
            candles_5m=candles(30, interval_ms=FIVE_MINUTES_MS),
            candles_15m=candles(9, interval_ms=FIFTEEN_MINUTES_MS),
            next_1m_open=100.0,
            execution_timestamp=execution_timestamp,
            buy_quote_usd=20.0,
        )
        self.assertEqual(result["status"], "REJECTED")
        self.assertEqual(result["reason"], "execution_before_5m_close")
        self.assertEqual(self.paper.ledger, [])
        self.assertEqual(self.paper.decision_history, [])

    def test_execution_during_latest_15m_candle_is_rejected(self):
        execution_timestamp = BASE_TIMESTAMP + 40 * FIFTEEN_MINUTES_MS - 1
        result = run_paper_step(
            paper=self.paper,
            candles_5m=candles(30, interval_ms=FIVE_MINUTES_MS),
            candles_15m=candles(40, interval_ms=FIFTEEN_MINUTES_MS),
            next_1m_open=100.0,
            execution_timestamp=execution_timestamp,
            buy_quote_usd=20.0,
        )
        self.assertEqual(result["status"], "REJECTED")
        self.assertEqual(result["reason"], "execution_before_15m_close")
        self.assertEqual(self.paper.ledger, [])
        self.assertEqual(self.paper.decision_history, [])

    def test_explicit_cost_mismatch_fails_closed_without_trade(self):
        result = run_paper_step(
            paper=self.paper,
            candles_5m=candles(30, interval_ms=FIVE_MINUTES_MS),
            candles_15m=candles(40, interval_ms=FIFTEEN_MINUTES_MS),
            next_1m_open=100.0,
            execution_timestamp=self.execution_timestamp,
            buy_quote_usd=20.0,
            fee_rate_per_side=0.002,
            slippage_rate_per_side=0.002,
        )
        self.assertEqual(result["status"], "REJECTED")
        self.assertEqual(result["reason"], "paper_cost_model_mismatch")
        self.assertEqual(self.paper.ledger, [])
    def test_invalid_next_open_fails_closed_before_engine_processing(self):
        result = run_paper_step(
            paper=self.paper,
            candles_5m=candles(30, interval_ms=FIVE_MINUTES_MS),
            candles_15m=candles(40, interval_ms=FIFTEEN_MINUTES_MS),
            next_1m_open=float("nan"),
            execution_timestamp=self.execution_timestamp,
            buy_quote_usd=20.0,
        )
        self.assertEqual(result["status"], "REJECTED")
        self.assertEqual(self.paper.usd_balance, 100.0)
        self.assertEqual(self.paper.ledger, [])

    def test_invalid_budget_fails_closed(self):
        result = run_paper_step(
            paper=self.paper,
            candles_5m=candles(30, interval_ms=FIVE_MINUTES_MS),
            candles_15m=candles(40, interval_ms=FIFTEEN_MINUTES_MS),
            next_1m_open=100.0,
            execution_timestamp=self.execution_timestamp,
            buy_quote_usd=True,
        )
        self.assertEqual(result["reason"], "invalid_buy_budget")
        self.assertEqual(self.paper.ledger, [])

    def test_buy_signal_uses_next_1m_open_not_signal_close(self):
        buy = {
            "action": "BUY", "execution_allowed": False, "probability": None,
            "evidence": ["test_buy"],
        }
        sell = {
            "action": "HOLD", "execution_allowed": False,
            "short_allowed": False, "sellable_btc": 0.0, "evidence": [],
        }
        regime = {
            "regime": "TREND_UP", "execution_allowed": False,
            "allow_buy_research": True, "allow_sell_research": False,
            "evidence": ["test_uptrend"],
        }
        with patch("paper_pipeline.evaluate_buy_intelligence", return_value=buy), \
             patch("paper_pipeline.evaluate_sell_intelligence", return_value=sell), \
             patch("paper_pipeline.classify_market_regime", return_value=regime):
            result = run_paper_step(
                paper=self.paper,
                candles_5m=candles(30, interval_ms=FIVE_MINUTES_MS),
                candles_15m=candles(40, interval_ms=FIFTEEN_MINUTES_MS),
                next_1m_open=123.45,
                execution_timestamp=self.execution_timestamp,
                buy_quote_usd=20.0,
            )
        self.assertEqual(result["decision"]["action"], "BUY")
        self.assertEqual(result["trade"]["status"], "FILLED")
        self.assertEqual(result["trade"]["reference_price"], 123.45)
        self.assertEqual(result["trade"]["fill_price"], 123.45 * 1.002)
        self.assertEqual(result["decision_event"]["decision_action"], "BUY")
        self.assertEqual(result["decision_event"]["trade_status"], "FILLED")
        self.assertEqual(len(result["decision_event"]["closed_5m_context"]), 3)
        self.assertEqual(len(result["decision_event"]["closed_15m_context"]), 3)
        self.assertEqual(result["decision_event"]["closed_5m_context"][-1]["timestamp"], BASE_TIMESTAMP + 29 * FIVE_MINUTES_MS)
        self.assertAlmostEqual(result["decision_event"]["position_btc_before"], 0.0)
        self.assertAlmostEqual(result["decision_event"]["position_btc_after"], self.paper.btc_balance)
        self.assertEqual(len(self.paper.decision_history), 1)
        self.assertAlmostEqual(self.paper.usd_balance, 80.0)
        self.assertGreater(self.paper.btc_balance, 0.0)

    def test_sell_decision_journal_records_inventory_and_costs(self):
        self.paper.btc_balance = 0.01
        sell = {
            "action": "SELL", "execution_allowed": False,
            "short_allowed": False, "sellable_btc": 0.01,
            "free_btc": 0.01,
            "evidence": ["confirmed_lower_low"],
        }
        buy = {
            "action": "HOLD", "execution_allowed": False,
            "probability": None, "evidence": [],
        }
        regime = {
            "regime": "TREND_DOWN", "execution_allowed": False,
            "allow_buy_research": False, "allow_sell_research": True,
            "evidence": ["15m_downtrend"],
        }
        with patch("paper_pipeline.evaluate_buy_intelligence", return_value=buy), \
             patch("paper_pipeline.evaluate_sell_intelligence", return_value=sell), \
             patch("paper_pipeline.classify_market_regime", return_value=regime):
            result = run_paper_step(
                paper=self.paper,
                candles_5m=candles(30, interval_ms=FIVE_MINUTES_MS),
                candles_15m=candles(40, interval_ms=FIFTEEN_MINUTES_MS),
                next_1m_open=100.0,
                execution_timestamp=self.execution_timestamp,
                buy_quote_usd=20.0,
            )
        event = result["decision_event"]
        self.assertEqual(event["decision_action"], "SELL")
        self.assertEqual(event["trade_status"], "FILLED")
        self.assertAlmostEqual(event["position_btc_before"], 0.01)
        self.assertAlmostEqual(event["position_btc_after"], 0.0)
        self.assertAlmostEqual(event["usd_balance_before"], 100.0)
        self.assertAlmostEqual(event["usd_balance_after"], self.paper.usd_balance)
        self.assertEqual(event["fee_rate_per_side"], self.paper.fee_rate)
        self.assertEqual(event["slippage_rate_per_side"], self.paper.slippage_rate)
        self.assertEqual(event["decision_schema_version"], 1)
        self.assertIn("decision_coordinator", event["strategy_components"])

    def test_sell_signal_is_capped_to_existing_paper_inventory(self):
        self.paper.btc_balance = 0.01
        sell = {
            "action": "SELL", "execution_allowed": False,
            "short_allowed": False, "sellable_btc": 0.5,
            "free_btc": 0.01,
            "evidence": ["test_sell"],
        }
        buy = {
            "action": "HOLD", "execution_allowed": False,
            "probability": None, "evidence": [],
        }
        regime = {
            "regime": "TREND_DOWN", "execution_allowed": False,
            "allow_buy_research": False, "allow_sell_research": True,
            "evidence": ["test_downtrend"],
        }
        with patch("paper_pipeline.evaluate_buy_intelligence", return_value=buy), \
             patch("paper_pipeline.evaluate_sell_intelligence", return_value=sell), \
             patch("paper_pipeline.classify_market_regime", return_value=regime):
            result = run_paper_step(
                paper=self.paper,
                candles_5m=candles(30, interval_ms=FIVE_MINUTES_MS),
                candles_15m=candles(40, interval_ms=FIFTEEN_MINUTES_MS),
                next_1m_open=100.0,
                execution_timestamp=self.execution_timestamp,
                buy_quote_usd=20.0,
            )
        self.assertEqual(result["decision"]["action"], "HOLD")
        self.assertEqual(result["trade"]["status"], "NO_TRADE")
        self.assertAlmostEqual(self.paper.btc_balance, 0.01)

    def test_non_list_or_non_mapping_candles_are_rejected_without_mutation(self):
        invalid_inputs = (
            (None, candles(40, interval_ms=FIFTEEN_MINUTES_MS)),
            (candles(30, interval_ms=FIVE_MINUTES_MS), None),
            ([None] + candles(29, interval_ms=FIVE_MINUTES_MS), candles(40, interval_ms=FIFTEEN_MINUTES_MS)),
            (candles(30, interval_ms=FIVE_MINUTES_MS), candles(39, interval_ms=FIFTEEN_MINUTES_MS) + [None]),
        )
        for five_minute, fifteen_minute in invalid_inputs:
            with self.subTest(five_minute_type=type(five_minute).__name__,
                              fifteen_minute_type=type(fifteen_minute).__name__):
                result = run_paper_step(
                    paper=self.paper,
                    candles_5m=five_minute,
                    candles_15m=fifteen_minute,
                    next_1m_open=100.0,
                    execution_timestamp=self.execution_timestamp,
                    buy_quote_usd=20.0,
                )
                self.assertEqual(result["status"], "REJECTED")
                self.assertEqual(result["reason"], "invalid_candle_input")
                self.assertEqual(self.paper.ledger, [])
                self.assertEqual(self.paper.decision_history, [])


if __name__ == "__main__":
    unittest.main()
