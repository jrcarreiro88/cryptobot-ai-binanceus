"""SQLite-backed PAPER ledger with durable client-order idempotency.

This store is simulation-only. It has no exchange client and cannot place live orders.
"""
from __future__ import annotations

import json
import sqlite3
from decimal import Decimal
from pathlib import Path
from typing import Any


class PaperLedger:
    def __init__(self, db_path: str | Path, initial_cash_usd: Any):
        self.db_path = str(db_path)
        self.initial_cash = Decimal(str(initial_cash_usd))
        if not self.initial_cash.is_finite() or self.initial_cash < 0:
            raise ValueError("Capital inicial PAPER inválido")
        with self._connect() as con:
            con.execute("""CREATE TABLE IF NOT EXISTS paper_account (
                id INTEGER PRIMARY KEY CHECK(id=1),
                cash_usd TEXT NOT NULL, btc TEXT NOT NULL)""")
            con.execute("""CREATE TABLE IF NOT EXISTS paper_orders (
                client_order_id TEXT PRIMARY KEY,
                side TEXT NOT NULL, payload TEXT NOT NULL)""")
            con.execute(
                "INSERT OR IGNORE INTO paper_account(id,cash_usd,btc) VALUES(1,?,?)",
                (str(self.initial_cash), "0"),
            )

    def _connect(self):
        con = sqlite3.connect(self.db_path, timeout=30, isolation_level=None)
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA synchronous=FULL")
        return con

    def balances(self) -> dict[str, Decimal]:
        with self._connect() as con:
            row = con.execute(
                "SELECT cash_usd,btc FROM paper_account WHERE id=1"
            ).fetchone()
        return {"cash_usd": Decimal(row[0]), "btc": Decimal(row[1])}

    def record_fill(self, client_order_id: str, side: str, quantity: Any,
                    quote_total_usd: Any, details: dict[str, Any]) -> dict[str, Any]:
        if not client_order_id:
            raise ValueError("client_order_id obrigatório")
        if side not in ("BUY", "SELL"):
            raise ValueError("Lado PAPER inválido")
        qty, quote = Decimal(str(quantity)), Decimal(str(quote_total_usd))
        if not qty.is_finite() or not quote.is_finite() or qty <= 0 or quote < 0:
            raise ValueError("Fill PAPER inválido")
        payload = dict(details, client_order_id=client_order_id, side=side,
                       quantity_btc=str(qty), quote_total_usd=str(quote),
                       status="FILLED")
        encoded = json.dumps(payload, default=str, separators=(",", ":"))
        con = self._connect()
        try:
            con.execute("BEGIN IMMEDIATE")
            account = con.execute(
                "SELECT cash_usd,btc FROM paper_account WHERE id=1"
            ).fetchone()
            cash, btc = Decimal(account[0]), Decimal(account[1])
            if side == "BUY":
                if quote > cash:
                    raise ValueError("Saldo USD PAPER insuficiente")
                cash -= quote
                btc += qty
            else:
                if qty != btc:
                    raise ValueError("Venda PAPER deve liquidar exatamente todo o saldo BTC")
                if qty > btc:
                    raise ValueError("Saldo BTC PAPER insuficiente")
                cash += quote
                btc -= qty
            con.execute(
                "INSERT INTO paper_orders(client_order_id,side,payload) VALUES(?,?,?)",
                (client_order_id, side, encoded),
            )
            con.execute(
                "UPDATE paper_account SET cash_usd=?,btc=? WHERE id=1",
                (str(cash), str(btc)),
            )
            con.commit()
            return payload
        except Exception:
            con.rollback()
            raise
        finally:
            con.close()

    def get_order(self, client_order_id: str) -> dict[str, Any] | None:
        with self._connect() as con:
            row = con.execute(
                "SELECT payload FROM paper_orders WHERE client_order_id=?",
                (client_order_id,),
            ).fetchone()
        return json.loads(row[0]) if row else None
