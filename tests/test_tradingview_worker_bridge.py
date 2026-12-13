import json
import sqlite3
import unittest
from unittest.mock import patch

import live_trader


class TradingViewWorkerBridgeTests(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(":memory:")
        self.con.execute("CREATE TABLE live_state (id INTEGER PRIMARY KEY, payload TEXT NOT NULL)")
        self.con.execute("INSERT INTO live_state(id,payload) VALUES(1,?)", (json.dumps({"daily_pnl": 0.0}),))
        self.con.execute("CREATE TABLE live_events (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, kind TEXT, payload TEXT)")
        self.con.execute(
            """
            CREATE TABLE tradingview_alerts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_id TEXT UNIQUE,
                action TEXT,
                symbol TEXT,
                price REAL,
                bar_time_ms INTEGER,
                received_at REAL,
                status TEXT,
                result TEXT,
                payload TEXT
            )
            """
        )
        self.bar_time = 1_700_000_000_000
        self.con.execute(
            """
            INSERT INTO tradingview_alerts
            (event_id,action,symbol,price,bar_time_ms,received_at,status,result,payload)
            VALUES('evt-1','buy','BTCUSD',100,?,?,'PENDING','','{}')
            """,
            (self.bar_time, live_trader.time.time()),
        )
        self.con.commit()
        self.state = {"daily_pnl": 0.0}

    def tearDown(self):
        self.con.close()

    def test_matching_local_pine_buy_reaches_existing_maybe_enter_path(self):
        plan = {
            "reference_entry": 100.0,
            "initial_stop": 99.5,
            "take_profit": 101.0,
            "atr": 1.0,
            "risk_distance": 0.5,
            "reward_distance": 1.0,
            "reward_risk": 2.0,
            "mid_line": 99.0,
            "breakeven_trigger_price": 100.5,
        }
        scalp = {"signal": "BUY", "plan": plan, "close": 100.0}

        def fake_enter(api, con, state, rules, signal_data, bar):
            self.assertEqual(signal_data["strategy_id"], "BTC_1M_SPOT_BLUE_MIDLINE_15")
            self.assertEqual(signal_data["midline_exit_enabled"], False)
            state["pending_entry"] = {"strategy_id": "BTC_1M_SPOT_BLUE_MIDLINE_15"}
            live_trader.save_state(con, state)

        with patch.object(live_trader, "LIVE_STRATEGY_ENABLED", True), patch.object(
            live_trader, "maybe_enter", side_effect=fake_enter
        ) as enter:
            live_trader.process_pending_tradingview_alerts(
                object(), self.con, self.state, {}, scalp, self.bar_time
            )

        enter.assert_called_once()
        row = self.con.execute("SELECT status FROM tradingview_alerts WHERE event_id='evt-1'").fetchone()
        self.assertEqual(row[0], "ORDER_SUBMITTED")

    def test_local_pine_buy_reaches_executor_without_webhook_alert(self):
        self.con.execute("DELETE FROM tradingview_alerts")
        self.con.commit()
        plan = {
            "reference_entry": 100.0,
            "initial_stop": 99.5,
            "take_profit": 101.0,
            "atr": 1.0,
            "risk_distance": 0.5,
            "reward_distance": 1.0,
            "reward_risk": 2.0,
            "mid_line": 99.0,
            "breakeven_trigger_price": 100.5,
        }
        scalp = {"signal": "BUY", "plan": plan, "close": 100.0}

        with patch.object(live_trader, "LIVE_STRATEGY_ENABLED", True), patch.object(
            live_trader, "maybe_enter"
        ) as enter:
            routed = live_trader.execute_local_pine_buy(
                object(), self.con, {}, scalp, self.bar_time
            )

        self.assertTrue(routed)
        enter.assert_called_once()
        signal_data = enter.call_args.args[4]
        self.assertEqual(signal_data["strategy_id"], "BTC_1M_SPOT_BLUE_MIDLINE_15")
        self.assertEqual(signal_data["entry_price"], 100.0)
        self.assertEqual(signal_data["stop_price"], 99.5)
        self.assertEqual(signal_data["target_price"], 101.0)
        self.assertFalse(signal_data["midline_exit_enabled"])

    def test_local_pine_buy_does_not_duplicate_an_existing_position(self):
        self.con.execute(
            "UPDATE live_state SET payload=? WHERE id=1",
            (json.dumps({"position": {"strategy_id": "BTC_1M_SPOT_BLUE_MIDLINE_15"}}),),
        )
        self.con.commit()
        scalp = {
            "signal": "BUY",
            "plan": {
                "reference_entry": 100.0, "initial_stop": 99.5,
                "take_profit": 101.0, "atr": 1.0, "risk_distance": 0.5,
                "reward_distance": 1.0, "reward_risk": 2.0,
                "mid_line": 99.0, "breakeven_trigger_price": 100.5,
            },
        }
        with patch.object(live_trader, "maybe_enter") as enter:
            routed = live_trader.execute_local_pine_buy(
                object(), self.con, {}, scalp, self.bar_time
            )
        self.assertFalse(routed)
        enter.assert_not_called()

    def test_non_buy_candidate_never_reaches_local_executor(self):
        with patch.object(live_trader, "maybe_enter") as enter:
            routed = live_trader.execute_local_pine_buy(
                object(), self.con, {}, {"signal": "HOLD", "plan": None}, self.bar_time
            )
        self.assertFalse(routed)
        enter.assert_not_called()

    def test_webhook_buy_is_rejected_when_local_pine_conditions_do_not_match(self):
        scalp = {"signal": "HOLD", "plan": None, "close": 100.0}
        with patch.object(live_trader, "LIVE_STRATEGY_ENABLED", True), patch.object(
            live_trader, "maybe_enter"
        ) as enter:
            live_trader.process_pending_tradingview_alerts(
                object(), self.con, self.state, {}, scalp, self.bar_time
            )
        enter.assert_not_called()
        row = self.con.execute("SELECT status FROM tradingview_alerts WHERE event_id='evt-1'").fetchone()
        self.assertEqual(row[0], "REJECTED_PINE_MISMATCH")

    def test_webhook_buy_for_an_old_candle_is_rejected(self):
        scalp = {"signal": "BUY", "plan": {"reference_entry":100}, "close":100}
        with patch.object(live_trader, "LIVE_STRATEGY_ENABLED", True), patch.object(
            live_trader, "maybe_enter"
        ) as enter:
            live_trader.process_pending_tradingview_alerts(
                object(), self.con, self.state, {}, scalp, self.bar_time + 60_000
            )
        enter.assert_not_called()
        row = self.con.execute("SELECT status FROM tradingview_alerts WHERE event_id='evt-1'").fetchone()
        self.assertEqual(row[0], "REJECTED_STALE_BAR")

    def test_alert_price_far_from_local_candle_is_rejected(self):
        scalp = {"signal": "BUY", "plan": {"reference_entry":100}, "close":100}
        self.con.execute("UPDATE tradingview_alerts SET price=102 WHERE event_id='evt-1'")
        self.con.commit()
        with patch.object(live_trader, "LIVE_STRATEGY_ENABLED", True), patch.object(
            live_trader, "maybe_enter"
        ) as enter:
            live_trader.process_pending_tradingview_alerts(
                object(), self.con, self.state, {}, scalp, self.bar_time
            )
        enter.assert_not_called()
        row = self.con.execute("SELECT status FROM tradingview_alerts WHERE event_id='evt-1'").fetchone()
        self.assertEqual(row[0], "REJECTED_PRICE_MISMATCH")


if __name__ == "__main__":
    unittest.main()
