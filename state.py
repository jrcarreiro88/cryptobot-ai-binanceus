import json
import os
import sqlite3
from contextlib import contextmanager


class StateStore:
    def __init__(self, path: str, allow_initialize: bool = True):
        existed = os.path.exists(path)
        if not existed and not allow_initialize:
            raise RuntimeError("Persistent state database is missing; refusing live startup to avoid losing track of bot-owned BTC")
        if existed and not allow_initialize:
            try:
                with sqlite3.connect(path) as check_db:
                    table = check_db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='state'").fetchone()
                    row = check_db.execute("SELECT payload FROM state WHERE id=1").fetchone() if table else None
                if not row:
                    raise RuntimeError("Persistent state database has no saved state; refusing live startup")
            except sqlite3.DatabaseError as exc:
                raise RuntimeError("Persistent state database is unreadable; refusing live startup") from exc
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        self.path = path
        with self.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS state (
                id INTEGER PRIMARY KEY CHECK (id=1),
                payload TEXT NOT NULL
            )""")
            db.execute("INSERT OR IGNORE INTO state(id,payload) VALUES(1,?)", (json.dumps({
                "lots": [], "last_signal_day": None, "skip_next_s1": False,
                "last_closed_trade_pnl": None, "campaign_pnl": 0.0,
                "campaign_system": None, "units_added": 0, "pending_order": None,
                "halted": False, "last_processed_bar": None, "last_order_ids": [],
                "paper_usd": 1000.0, "paper_btc": 0.0,
                "s1_filter_version": 0, "s1_virtual_signal": None,
                "last_s1_breakout_winner": None, "last_s1_signal_day": None,
                "last_s2_signal_day": None,
            }),))

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=15)
        try:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=FULL")
            yield db
            db.commit()
        finally:
            db.close()

    def load(self) -> dict:
        with self.connect() as db:
            row = db.execute("SELECT payload FROM state WHERE id=1").fetchone()
        return json.loads(row[0])

    def save(self, payload: dict) -> None:
        with self.connect() as db:
            db.execute("UPDATE state SET payload=? WHERE id=1", (json.dumps(payload),))
