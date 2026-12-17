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

    def fetch_ohlcv(self, symbol, timeframe="1m", limit=120):
        self.ohlcv_request = (symbol, timeframe, limit)
        return [
            [1797000060000, 90000.0, 90200.0, 89950.0, 90150.0, 10.0],
            [1797000000000, 89900.0, 90100.0, 89800.0, 90000.0, 12.5],
            [1797000120000, 90000.0, 89900.0, 90100.0, 90200.0, 1.0],
            [True, 1, 2, 1, 2, 3],
            [1797000180000, 90000.0, float("nan"), 89900.0, 90100.0, 1.0],
        ]

    def fetch_balance(self):
        self.balance_calls += 1
        return {
            "USD": {"free": 12.34, "locked": 2.0, "total": 14.34},
            "BTC": {"free": 0.0012, "locked": 0.0003, "total": 0.0015},
        }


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
        def scalar_values(value):
            if isinstance(value, dict):
                for nested in value.values():
                    yield from scalar_values(nested)
            elif isinstance(value, list):
                for nested in value:
                    yield from scalar_values(nested)
            else:
                yield value
        public_values = list(scalar_values(d))
        # Compare typed numeric values, not substrings in timestamps (e.g.
        # "9.5" can accidentally occur inside an ISO timestamp).
        for private_value in (50000.0, 0.00019, 9.5, 12.5, 0.42):
            self.assertNotIn(private_value, public_values)
        self.assertIn("Modo PAPER", " ".join(d["safety"]))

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
        def scalar_values(value):
            if isinstance(value, dict):
                for nested in value.values():
                    yield from scalar_values(nested)
            elif isinstance(value, list):
                for nested in value:
                    yield from scalar_values(nested)
            else:
                yield value
        public_values = list(scalar_values(d))
        for private_value in (51000, 0.0001, 5.1, 50000, 52000, -0.1):
            self.assertNotIn(private_value, public_values)

    def test_live_dashboard_reads_free_and_locked_wallet_balances(self):
        exchange = NoBalanceExchange()
        d = dashboard_snapshot(self.con, exchange=exchange, live_mode=True)
        self.assertEqual(d["price"], 90000.0)
        self.assertEqual(exchange.symbol, "BTC/USD")
        self.assertEqual(exchange.balance_calls, 1)
        self.assertEqual(d["wallet_balances"]["status"], "ok")
        self.assertEqual(d["wallet_balances"]["USD"], {
            "free": 12.34, "locked": 2.0, "total": 14.34
        })
        self.assertEqual(d["wallet_balances"]["BTC"], {
            "free": 0.0012, "locked": 0.0003, "total": 0.0015
        })
        self.assert_private_fields_absent(d)

    def test_paper_dashboard_does_not_query_private_wallet_balances(self):
        exchange = NoBalanceExchange()
        d = dashboard_snapshot(self.con, exchange=exchange, live_mode=False)
        self.assertEqual(exchange.balance_calls, 0)
        self.assertEqual(d["wallet_balances"]["status"], "unavailable")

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

    def test_chart_snapshot_filters_non_finite_public_signal_values(self):
        from dashboard import dashboard_chart_snapshot
        con = sqlite3.connect(":memory:")
        con.execute("CREATE TABLE bot_state (id INTEGER PRIMARY KEY, payload TEXT)")
        con.execute(
            "INSERT INTO bot_state (id, payload) VALUES (1, ?)",
            (json.dumps({"pine_scalping_candidate": {
                "signal": "HOLD", "rsi": float("nan"),
                "atr": float("inf"), "volume_ratio": 1.25,
                "private_key": "must_not_be_exposed"
            }}),),
        )
        data = dashboard_chart_snapshot(NoBalanceExchange(), con, False)
        self.assertEqual(data["strategy_signal"], {
            "signal": "HOLD", "volume_ratio": 1.25
        })
        self.assertNotIn("private_key", data["strategy_signal"])
        con.close()

    def test_chart_api_returns_ohlcv_and_does_not_query_private_balances(self):
        from dashboard import make_handler
        from http.server import ThreadingHTTPServer
        exchange = NoBalanceExchange()
        handler = make_handler(None, exchange, False)
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{server.server_port}/api/chart"
            with urllib.request.urlopen(url, timeout=5) as response:
                self.assertEqual(response.status, 200)
                data = json.loads(response.read().decode("utf-8"))
            self.assertEqual(exchange.ohlcv_request, ("BTC/USD", "1m", 120))
            self.assertEqual(len(data["bars"]), 2)
            self.assertEqual([bar["time"] for bar in data["bars"]],
                             [1797000000, 1797000060])
            self.assertEqual([bar["close"] for bar in data["bars"]],
                             [90000.0, 90150.0])
            self.assertEqual(data["current_price"], 90000.0)
            self.assertEqual(exchange.balance_calls, 0)
            self.assertEqual(data["events"], [])
            self.assertEqual(data["activity"], [])
            self.assertIsNone(data["position"])
            self.assertNotIn("balances", data)
            self.assertNotIn("wallet_balances", data)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
