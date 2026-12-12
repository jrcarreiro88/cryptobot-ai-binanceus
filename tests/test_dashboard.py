import json
import sqlite3
import unittest

from dashboard import dashboard_snapshot


class NoBalanceExchange:
    def __init__(self):
        self.balance_calls = 0

    def fetch_ticker(self, symbol):
        self.symbol = symbol
        return {"last": 90000.0}

    def fetch_balance(self):
        self.balance_calls += 1
        raise AssertionError("The public dashboard must not read private balances.")


class DashboardTests(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(":memory:")
        self.con.execute("CREATE TABLE bot_state(id INTEGER PRIMARY KEY, payload TEXT)")
        self.con.execute("CREATE TABLE events(id INTEGER PRIMARY KEY, ts TEXT, kind TEXT, payload TEXT)")
        self.con.execute("INSERT INTO bot_state VALUES(1,?)", (json.dumps({
            "cash": 12.5,
            "daily_pnl": 0.42,
            "last_cycle_at": "2026-12-11T10:00:00+00:00",
            "last_signal": "HOLD",
            "strategy_reason": "Aguardando confirmação",
            "btc_brain": {"signal": "HOLD", "rsi": 52.1},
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

    def assert_private_fields_absent(self, data):
        for field in (
            "position", "balances", "events", "daily_pnl", "exposure",
            "paper_cash", "halt_reason", "last_error"
        ):
            self.assertNotIn(field, data)

    def test_public_paper_snapshot_shows_only_market_and_signal_status(self):
        d = dashboard_snapshot(self.con, live_mode=False)
        self.assertEqual(d["mode"], "PAPER")
        self.assertEqual(d["last_signal"], "HOLD")
        self.assertEqual(d["btc_brain"]["signal"], "HOLD")
        self.assertEqual(d["strategy_reason"], "Aguardando confirmação")
        self.assert_private_fields_absent(d)
        public_text = json.dumps(d)
        for private_value in ("50000", "0.00019", "9.5", "12.5", "0.42"):
            self.assertNotIn(private_value, public_text)
        self.assertIn("Modo PAPER", " ".join(d["safety"]))

    def test_public_live_snapshot_does_not_expose_position_or_trades(self):
        self.con.execute("CREATE TABLE live_state(id INTEGER PRIMARY KEY, payload TEXT)")
        self.con.execute("CREATE TABLE live_events(id INTEGER PRIMARY KEY, ts TEXT, kind TEXT, payload TEXT)")
        self.con.execute("INSERT INTO live_state VALUES(1,?)", (json.dumps({
            "position": {"entry": 51000, "qty": 0.0001, "quoteCost": 5.1,
                         "stop": 50000, "target": 52000, "protection": "CONFIRMED"},
            "daily_pnl": -0.1, "halted": False, "last_signal": "HOLD",
            "btc_brain": {"signal": "HOLD"}
        }),))
        self.con.execute("INSERT INTO live_events VALUES(1,?,?,?)", (
            "2026-12-11T10:01:00+00:00", "OCO_CONFIRMED",
            json.dumps({"stop": 50000, "target": 52000, "qty": 0.0001})
        ))
        self.con.commit()
        d = dashboard_snapshot(self.con, live_mode=True)
        self.assertEqual(d["mode"], "LIVE")
        self.assertEqual(d["last_signal"], "HOLD")
        self.assertEqual(d["btc_brain"]["signal"], "HOLD")
        self.assert_private_fields_absent(d)
        public_text = json.dumps(d)
        for private_value in ("51000", "0.0001", "5.1", "50000", "52000", "-0.1"):
            self.assertNotIn(private_value, public_text)

    def test_public_dashboard_reads_market_price_but_never_account_balance(self):
        exchange = NoBalanceExchange()
        d = dashboard_snapshot(self.con, exchange=exchange, live_mode=True)
        self.assertEqual(d["price"], 90000.0)
        self.assertEqual(exchange.symbol, "BTC/USD")
        self.assertEqual(exchange.balance_calls, 0)
        self.assert_private_fields_absent(d)

    def test_snapshot_without_tables_is_safe(self):
        con = sqlite3.connect(":memory:")
        d = dashboard_snapshot(con, live_mode=False)
        self.assertEqual(d["mode"], "PAPER")
        self.assertEqual(d["last_signal"], "HOLD")
        self.assert_private_fields_absent(d)
        con.close()


if __name__ == "__main__":
    unittest.main()
