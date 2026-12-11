import json
import sqlite3
import unittest

from dashboard import dashboard_snapshot


class DashboardTests(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(":memory:")
        self.con.execute("CREATE TABLE bot_state(id INTEGER PRIMARY KEY, payload TEXT)")
        self.con.execute("CREATE TABLE events(id INTEGER PRIMARY KEY, ts TEXT, kind TEXT, payload TEXT)")
        self.con.execute("INSERT INTO bot_state VALUES(1,?)", (json.dumps({
            "cash": 12.5, "daily_pnl": 0.42,
            "position": {"entry": 50000, "qty": 0.00019, "cost": 9.5,
                         "stop": 49000, "target": 51250}
        }),))
        self.con.execute("INSERT INTO events VALUES(1,?,?,?)", (
            "2026-12-11T10:00:00+00:00", "PAPER_BUY",
            json.dumps({"price": 50000, "qty": 0.00019, "notional": 9.5})
        ))
        self.con.commit()

    def tearDown(self):
        self.con.close()

    def test_paper_snapshot_contains_position_and_event(self):
        d = dashboard_snapshot(self.con, live_mode=False)
        self.assertEqual(d["mode"], "PAPER")
        self.assertEqual(d["paper_cash"], 12.5)
        self.assertEqual(d["position"]["entry"], 50000)
        self.assertEqual(d["events"][0]["kind"], "PAPER_BUY")
        self.assertEqual(d["events"][0]["value"], 9.5)
        self.assertIn("nenhuma ordem real", " ".join(d["safety"]))

    def test_live_snapshot_uses_live_state_and_live_events(self):
        self.con.execute("CREATE TABLE live_state(id INTEGER PRIMARY KEY, payload TEXT)")
        self.con.execute("CREATE TABLE live_events(id INTEGER PRIMARY KEY, ts TEXT, kind TEXT, payload TEXT)")
        self.con.execute("INSERT INTO live_state VALUES(1,?)", (json.dumps({
            "position": {"entry": 51000, "qty": 0.0001, "quoteCost": 5.1,
                         "stop": 50000, "target": 52000, "protection": "CONFIRMED"},
            "daily_pnl": -0.1, "halted": False
        }),))
        self.con.execute("INSERT INTO live_events VALUES(1,?,?,?)", (
            "2026-12-11T10:01:00+00:00", "OCO_CONFIRMED",
            json.dumps({"stop": 50000, "target": 52000, "qty": 0.0001})
        ))
        self.con.commit()
        d = dashboard_snapshot(self.con, live_mode=True)
        self.assertEqual(d["mode"], "LIVE")
        self.assertEqual(d["position"]["protection"], "CONFIRMED")
        self.assertEqual(d["events"][0]["kind"], "OCO_CONFIRMED")
        self.assertEqual(d["exposure"], 5.1)

    def test_snapshot_without_tables_is_safe(self):
        con = sqlite3.connect(":memory:")
        d = dashboard_snapshot(con, live_mode=False)
        self.assertEqual(d["mode"], "PAPER")
        self.assertEqual(d["events"], [])
        con.close()


if __name__ == "__main__":
    unittest.main()
