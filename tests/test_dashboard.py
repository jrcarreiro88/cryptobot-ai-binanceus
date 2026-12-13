import json
import os
import sqlite3
import tempfile
import threading
import unittest
import urllib.request

from dashboard import dashboard_snapshot, make_handler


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
            "pine_scalping_candidate": {"signal": "HOLD", "rsi": 52.1},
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
        self.assertEqual(d["pine_scalping_candidate"]["signal"], "HOLD")
        self.assertEqual(d["strategy_reason"], "Aguardando confirmação")
        self.assert_private_fields_absent(d)
        # Exclude the generated timestamp from numeric leak checks so its
        # fractional seconds cannot coincidentally contain a private test value.
        public_payload = {key: value for key, value in d.items() if key != "updated_at"}
        public_text = json.dumps(public_payload)
        for private_value in ("50000", "0.00019", "9.5", "12.5", "0.42"):
            self.assertNotIn(private_value, public_text)
        self.assertIn("Modo PAPER", " ".join(d["safety"]))

    def test_paper_dashboard_reports_ledger_presence_without_exposing_it(self):
        self.con.execute("CREATE TABLE live_state(id INTEGER PRIMARY KEY, payload TEXT)")
        self.con.execute("INSERT INTO live_state VALUES(1,?)", (json.dumps({
            "last_cycle_at": "2026-12-13T22:00:00+00:00",
            "last_signal": "HOLD",
            "paper_ledger": {
                "cash_usd": "20.00",
                "asset_btc": "0",
                "created_at_ms": 1797200000000,
                "orders": {},
                "oco_groups": {},
            },
        }),))
        self.con.commit()

        d = dashboard_snapshot(
            self.con, live_mode=True, execution_mode="PAPER"
        )
        self.assertEqual(d["mode"], "PAPER")
        self.assertIs(d["paper_ledger_initialized"], True)
        self.assertEqual(d["paper_ledger_created_at_ms"], 1797200000000)
        self.assert_private_fields_absent(d)
        public_text = json.dumps(d)
        self.assertNotIn("cash_usd", public_text)
        self.assertNotIn("asset_btc", public_text)

    def test_paper_dashboard_reports_missing_ledger_as_false(self):
        self.con.execute("CREATE TABLE live_state(id INTEGER PRIMARY KEY, payload TEXT)")
        self.con.execute("INSERT INTO live_state VALUES(1,?)", (json.dumps({
            "last_signal": "HOLD",
        }),))
        self.con.commit()

        d = dashboard_snapshot(
            self.con, live_mode=True, execution_mode="PAPER"
        )
        self.assertIs(d["paper_ledger_initialized"], False)
        self.assertIsNone(d["paper_ledger_created_at_ms"])
        public_text = json.dumps(d)
        self.assertNotIn("cash_usd", public_text)
        self.assertNotIn("asset_btc", public_text)

    def test_public_live_snapshot_does_not_expose_position_or_trades(self):
        self.con.execute("CREATE TABLE live_state(id INTEGER PRIMARY KEY, payload TEXT)")
        self.con.execute("CREATE TABLE live_events(id INTEGER PRIMARY KEY, ts TEXT, kind TEXT, payload TEXT)")
        self.con.execute("INSERT INTO live_state VALUES(1,?)", (json.dumps({
            "position": {"entry": 51000, "qty": 0.0001, "quoteCost": 5.1,
                         "stop": 50000, "target": 52000, "protection": "CONFIRMED"},
            "daily_pnl": -0.1, "halted": False, "last_signal": "HOLD",
            "pine_scalping_candidate": {"signal": "HOLD"}
        }),))
        self.con.execute("INSERT INTO live_events VALUES(1,?,?,?)", (
            "2026-12-11T10:01:00+00:00", "OCO_CONFIRMED",
            json.dumps({"stop": 50000, "target": 52000, "qty": 0.0001})
        ))
        self.con.commit()
        d = dashboard_snapshot(self.con, live_mode=True)
        self.assertEqual(d["mode"], "LIVE")
        self.assertEqual(d["last_signal"], "HOLD")
        self.assertEqual(d["pine_scalping_candidate"]["signal"], "HOLD")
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

    def test_http_handler_reads_database_from_its_own_thread_connection(self):
        fd, path = tempfile.mkstemp(suffix=".sqlite3")
        os.close(fd)
        server = None
        db = None
        thread = None
        try:
            db = sqlite3.connect(path)
            db.execute("CREATE TABLE live_state(id INTEGER PRIMARY KEY, payload TEXT)")
            db.execute("CREATE TABLE live_events(id INTEGER PRIMARY KEY, ts TEXT, kind TEXT, payload TEXT)")
            db.execute("INSERT INTO live_state VALUES(1,?)", (json.dumps({
                "last_cycle_at": "2026-12-12T22:10:00+00:00",
                "last_signal": "HOLD",
                "pine_scalping_candidate": {
                    "signal": "HOLD", "rsi": 48.2, "mid_line": 89000
                },
                "strategy_reason": "Aguardando cruzamento da Linha Azul",
                "position": {"entry": 70000, "qty": 0.2, "quoteCost": 14000},
                "daily_pnl": 678.90
            }),))
            db.commit()
            handler = make_handler(path, NoBalanceExchange(), True)
            from http.server import ThreadingHTTPServer
            server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            url = f"http://127.0.0.1:{server.server_port}/api/dashboard"
            with urllib.request.urlopen(url, timeout=5) as response:
                self.assertEqual(response.status, 200)
                data = json.loads(response.read().decode("utf-8"))
            self.assertEqual(data["last_cycle_at"], "2026-12-12T22:10:00+00:00")
            self.assertEqual(data["pine_scalping_candidate"]["signal"], "HOLD")
            self.assertEqual(data["pine_scalping_candidate"]["mid_line"], 89000)
            self.assert_private_fields_absent(data)
            self.assertNotIn("14000", json.dumps(data))
        finally:
            if server is not None:
                server.shutdown()
                server.server_close()
            if thread is not None:
                thread.join(timeout=2)
            if db is not None:
                db.close()
            if os.path.exists(path):
                os.unlink(path)

    def test_snapshot_without_tables_is_safe(self):
        con = sqlite3.connect(":memory:")
        d = dashboard_snapshot(con, live_mode=False)
        self.assertEqual(d["mode"], "PAPER")
        self.assertEqual(d["last_signal"], "HOLD")
        self.assert_private_fields_absent(d)
        con.close()


if __name__ == "__main__":
    unittest.main()
