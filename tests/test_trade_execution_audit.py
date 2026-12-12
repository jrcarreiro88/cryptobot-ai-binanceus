import json
import sqlite3
import unittest

from live_trader import audit_trade_stage


class TradeExecutionAuditTests(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(":memory:")
        self.con.execute(
            "CREATE TABLE live_events (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, kind TEXT, payload TEXT)"
        )

    def tearDown(self):
        self.con.close()

    def test_stage_is_persisted_as_a_structured_audit_event(self):
        audit_trade_stage(
            self.con,
            "ORDER_TEST_ACCEPTED",
            symbol="BTCUSD",
            quote_budget=15.0,
            signal_bar=123,
        )

        row = self.con.execute(
            "SELECT kind,payload FROM live_events ORDER BY id DESC LIMIT 1"
        ).fetchone()
        self.assertEqual(row[0], "TRADE_EXECUTION_AUDIT")
        self.assertEqual(
            json.loads(row[1]),
            {
                "stage": "ORDER_TEST_ACCEPTED",
                "symbol": "BTCUSD",
                "quote_budget": 15.0,
                "signal_bar": 123,
            },
        )

    def test_each_call_creates_a_separate_audit_record(self):
        audit_trade_stage(self.con, "ORDER_TEST_ACCEPTED", symbol="BTCUSD")
        audit_trade_stage(self.con, "LIVE_BUY_SUBMITTED", symbol="BTCUSD")

        rows = self.con.execute(
            "SELECT payload FROM live_events ORDER BY id"
        ).fetchall()
        stages = [json.loads(row[0])["stage"] for row in rows]
        self.assertEqual(stages, ["ORDER_TEST_ACCEPTED", "LIVE_BUY_SUBMITTED"])


if __name__ == "__main__":
    unittest.main()
