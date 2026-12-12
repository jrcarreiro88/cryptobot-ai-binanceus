"""Persistent, auditable strategy outcome memory (SQLite; no order execution)."""
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any


class StrategyMemory:
    def __init__(self, db_path: str = "data/strategy_memory.sqlite3"):
        self.db_path = str(db_path)
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS decisions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                strategy TEXT NOT NULL,
                regime TEXT NOT NULL,
                decision TEXT NOT NULL,
                score REAL NOT NULL,
                evidence TEXT NOT NULL DEFAULT '',
                outcome_r REAL,
                outcome_recorded INTEGER NOT NULL DEFAULT 0
            )""")
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_decisions_strategy_regime "
                "ON decisions(strategy, regime)"
            )

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.db_path, timeout=10)
        db.row_factory = sqlite3.Row
        return db

    def record_decision(
        self, strategy: str, regime: str, decision: str,
        score: float, evidence: str = ""
    ) -> int:
        if not strategy or not regime or decision not in {"BUY", "SELL", "HOLD"}:
            raise ValueError("strategy/regime obrigatórios e decisão inválida")
        with self._connect() as db:
            cur = db.execute(
                "INSERT INTO decisions(strategy,regime,decision,score,evidence) "
                "VALUES(?,?,?,?,?)",
                (strategy, regime, decision, float(score), str(evidence)[:4000]),
            )
            return int(cur.lastrowid)

    def record_outcome(self, decision_id: int, outcome_r: float) -> None:
        if not isinstance(outcome_r, (int, float)):
            raise ValueError("outcome_r deve ser numérico")
        with self._connect() as db:
            cur = db.execute(
                "UPDATE decisions SET outcome_r=?, outcome_recorded=1 "
                "WHERE id=? AND outcome_recorded=0",
                (float(outcome_r), int(decision_id)),
            )
            if cur.rowcount != 1:
                raise ValueError("decisão inexistente ou resultado já registrado")

    def stats(
        self, strategy: str, regime: str, min_samples: int = 20
    ) -> dict[str, Any]:
        with self._connect() as db:
            row = db.execute(
                """SELECT COUNT(*) n, AVG(outcome_r) avg_r,
                   SUM(CASE WHEN outcome_r>0 THEN 1 ELSE 0 END) wins,
                   SUM(CASE WHEN outcome_r>0 THEN outcome_r ELSE 0 END) gross_profit,
                   SUM(CASE WHEN outcome_r<0 THEN -outcome_r ELSE 0 END) gross_loss
                   FROM decisions
                   WHERE strategy=? AND regime=? AND outcome_recorded=1""",
                (strategy, regime),
            ).fetchone()
        n = int(row["n"] or 0)
        wins = int(row["wins"] or 0)
        gross_loss = float(row["gross_loss"] or 0)
        gross_profit = float(row["gross_profit"] or 0)
        return {
            "strategy": strategy,
            "regime": regime,
            "samples": n,
            "mean_r": float(row["avg_r"]) if row["avg_r"] is not None else None,
            "win_rate": wins / n if n else None,
            "profit_factor": gross_profit / gross_loss if gross_loss > 0 else None,
            "eligible_for_adaptation": n >= int(min_samples),
            "note": "Estatística descritiva; não prova vantagem futura.",
        }
