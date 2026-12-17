"""Persistent, idempotent, execution-free PAPER engine for Neo Wilder.

The caller supplies only completed OHLCV candles. Signals are recorded after a
5m close, entries fill at the next 5m open, and all fills include configured
adverse slippage and per-side fees. State and trade history survive restarts.
This module never creates an exchange client or submits an order.
"""
from __future__ import annotations

import json
import math
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Sequence

from paper_decision import evaluate_paper_intent


FIVE_MINUTES_MS = 300_000
FIFTEEN_MINUTES_MS = 900_000
ONE_DAY_MS = 86_400_000


def _json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _validate_rows(rows: Sequence[Sequence[Any]], label: str) -> list[list[Any]]:
    parsed: list[list[Any]] = []
    previous_ts: int | None = None
    for row in rows:
        if len(row) < 6:
            raise ValueError(f"Cada candle {label} precisa conter timestamp e OHLCV.")
        ts = int(row[0])
        values = [float(value) for value in row[1:6]]
        if not all(math.isfinite(value) for value in values):
            raise ValueError(f"Candle {label} contém valor não finito.")
        open_price, high, low, close, volume = values
        if min(open_price, high, low, close) <= 0 or volume < 0:
            raise ValueError(f"Candle {label} contém preço/volume inválido.")
        if high < max(open_price, close, low) or low > min(open_price, close, high):
            raise ValueError(f"Candle {label} contém OHLC inconsistente.")
        if previous_ts is not None and ts <= previous_ts:
            raise ValueError(f"Candles {label} precisam estar em ordem cronológica.")
        parsed.append([ts, *values])
        previous_ts = ts
    return parsed


class PaperEngine:
    """SQLite-backed PAPER portfolio and decision state machine."""

    def __init__(
        self,
        db_path: str | Path,
        *,
        initial_equity: float = 10_000.0,
        fee_rate: float = 0.0002,
        slippage: float = 0.0005,
        position_fraction: float = 0.95,
        analyzer: Callable[..., dict[str, Any]] | None = None,
        runner: Callable[..., dict[str, Any]] | None = None,
    ) -> None:
        if initial_equity <= 0:
            raise ValueError("initial_equity precisa ser positivo.")
        if fee_rate < 0 or slippage < 0 or slippage >= 1:
            raise ValueError("fee_rate/slippage inválidos.")
        if not 0 < position_fraction <= 1:
            raise ValueError("position_fraction precisa estar em (0, 1].")
        self.db_path = str(db_path)
        self.initial_equity = float(initial_equity)
        self.fee_rate = float(fee_rate)
        self.slippage = float(slippage)
        self.position_fraction = float(position_fraction)
        if analyzer is None:
            from neo_wilder_strategy import analyze
            analyzer = analyze
        if runner is None:
            from intelligent_profit_runner import evaluate_profit_runner
            runner = evaluate_profit_runner
        self.analyzer = analyzer
        self.runner = runner
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.db_path, timeout=15)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout=15000")
        connection.execute("PRAGMA foreign_keys=ON")
        return connection

    @contextmanager
    def _connection(self):
        connection = self._connect()
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def _initialize(self) -> None:
        if self.db_path != ":memory:":
            Path(self.db_path).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute(
                "CREATE TABLE IF NOT EXISTS paper_state ("
                "id INTEGER PRIMARY KEY CHECK (id = 1), payload TEXT NOT NULL)"
            )
            connection.execute(
                "CREATE TABLE IF NOT EXISTS paper_decisions ("
                "bar_open_time_ms INTEGER PRIMARY KEY, intent TEXT NOT NULL, "
                "reason TEXT NOT NULL, payload TEXT NOT NULL)"
            )
            connection.execute(
                "CREATE TABLE IF NOT EXISTS paper_trades ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, exit_time_ms INTEGER NOT NULL, "
                "payload TEXT NOT NULL)"
            )
            row = connection.execute("SELECT payload FROM paper_state WHERE id=1").fetchone()
            if row is None:
                state = {
                    "equity": self.initial_equity,
                    "position": None,
                    "pending_entry": None,
                    "runner_state": None,
                    "last_processed_bar_open_time_ms": None,
                }
                connection.execute(
                    "INSERT INTO paper_state (id, payload) VALUES (1, ?)", (_json(state),)
                )

    def _read_state(self, connection: sqlite3.Connection) -> dict[str, Any]:
        row = connection.execute("SELECT payload FROM paper_state WHERE id=1").fetchone()
        if row is None:
            raise RuntimeError("Estado PAPER não inicializado.")
        return json.loads(row["payload"])

    def _write_state(self, connection: sqlite3.Connection, state: dict[str, Any]) -> None:
        connection.execute(
            "UPDATE paper_state SET payload=? WHERE id=1", (_json(state),)
        )

    def _close_position(
        self,
        connection: sqlite3.Connection,
        state: dict[str, Any],
        *,
        reference_price: float,
        timestamp_ms: int,
        reason: str,
    ) -> dict[str, Any]:
        position = state["position"]
        exit_price = float(reference_price) * (1.0 - self.slippage)
        quantity = float(position["quantity"])
        exit_fee = exit_price * quantity * self.fee_rate
        gross_pnl = (exit_price - float(position["entry_price"])) * quantity
        entry_fee = float(position["entry_fee"])
        fees = entry_fee + exit_fee
        net_pnl = gross_pnl - fees
        trade = {
            **position,
            "exit_time_ms": int(timestamp_ms),
            "exit_price": exit_price,
            "exit_reason": reason,
            "gross_pnl": gross_pnl,
            "fees": fees,
            "entry_fee": entry_fee,
            "exit_fee": exit_fee,
            "net_pnl": net_pnl,
        }
        connection.execute(
            "INSERT INTO paper_trades (exit_time_ms, payload) VALUES (?, ?)",
            (int(timestamp_ms), _json(trade)),
        )
        state["equity"] = float(state["equity"]) + net_pnl
        state["position"] = None
        state["runner_state"] = None
        return {"type": "POSITION_CLOSED", "reason": reason, "trade": trade}

    def process_closed_candles(
        self,
        candles_5m: Sequence[Sequence[Any]],
        candles_15m: Sequence[Sequence[Any]],
        candles_1d: Sequence[Sequence[Any]],
    ) -> dict[str, Any]:
        """Process one newly closed 5m bar; repeated/older bars are no-ops.

        Higher timeframes must contain only bars whose scheduled close has
        passed. The engine validates chronology but deliberately leaves
        exchange fetching and candle-close scheduling to its caller.
        """
        five = _validate_rows(candles_5m, "5m")
        fifteen = _validate_rows(candles_15m, "15m")
        daily = _validate_rows(candles_1d, "1d")
        if not five:
            raise ValueError("É necessário fornecer pelo menos um candle 5m fechado.")
        latest = five[-1]
        timestamp_ms = int(latest[0])
        # Enforce a common decision-time cutoff across timeframes. A higher-
        # timeframe candle is usable only when its scheduled close has passed
        # by the close of the 5m decision candle.
        decision_cutoff_ms = timestamp_ms + FIVE_MINUTES_MS - 1
        fifteen = [
            row for row in fifteen
            if int(row[0]) + FIFTEEN_MINUTES_MS - 1 <= decision_cutoff_ms
        ]
        daily = [
            row for row in daily
            if int(row[0]) + ONE_DAY_MS - 1 <= decision_cutoff_ms
        ]
        events: list[dict[str, Any]] = []
        intent = "HOLD"
        reason = "Aguardando análise."
        analysis: dict[str, Any] = {}

        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                state = self._read_state(connection)
                previous_bar = state.get("last_processed_bar_open_time_ms")
                if previous_bar is not None and timestamp_ms <= int(previous_bar):
                    connection.rollback()
                    return {
                        "intent": "HOLD",
                        "reason": "Candle repetido ou atrasado; nenhuma decisão duplicada.",
                        "duplicate": True,
                        "events": [],
                        "bar_open_time_ms": timestamp_ms,
                    }

                pending = state.get("pending_entry")
                pending_processed = pending is not None and timestamp_ms > int(pending["signal_time_ms"])
                if pending_processed:
                    fill_price = float(latest[1]) * (1.0 + self.slippage)
                    stop_price = float(pending["stop_price"])
                    target_price = float(pending["target_price"])
                    state["pending_entry"] = None
                    if not stop_price < fill_price < target_price:
                        events.append({
                            "type": "ENTRY_CANCELLED",
                            "reason": "Abertura seguinte ficou fora da faixa planejada entre stop e alvo.",
                            "reference_open": float(latest[1]),
                            "estimated_fill_price": fill_price,
                            "stop_price": stop_price,
                            "target_price": target_price,
                        })
                        reason = "Entrada cancelada: gap/slippage invalidou o risco-retorno planejado."
                    else:
                        budget = float(state["equity"]) * self.position_fraction
                        notional = budget / (1.0 + self.fee_rate)
                        entry_fee = notional * self.fee_rate
                        quantity = notional / fill_price
                        state["position"] = {
                            "entry_signal_time_ms": int(pending["signal_time_ms"]),
                            "entry_time_ms": timestamp_ms,
                            "entry_price": fill_price,
                            "quantity": quantity,
                            "notional": notional,
                            "entry_fee": entry_fee,
                            "stop_price": stop_price,
                            "target_price": target_price,
                            "setup_type": str(pending.get("setup_type") or "UNKNOWN"),
                        }
                        events.append({
                            "type": "ENTRY_FILLED",
                            "fill_price": fill_price,
                            "quantity": quantity,
                            "entry_fee": entry_fee,
                        })
                        reason = "Entrada PAPER preenchida na abertura do próximo candle 5m."

                position = state.get("position")
                if position is not None:
                    open_price, high, low, close = (float(latest[i]) for i in range(1, 5))
                    stop = float(position["stop_price"])
                    target = float(position["target_price"])
                    exit_reference: float | None = None
                    exit_reason: str | None = None
                    if open_price <= stop:
                        exit_reference, exit_reason = open_price, "STOP_GAP"
                    elif open_price >= target:
                        exit_reference, exit_reason = open_price, "TARGET_GAP"
                    elif low <= stop and high >= target:
                        exit_reference, exit_reason = stop, "BOTH_TOUCHED_STOP_FIRST"
                    elif low <= stop:
                        exit_reference, exit_reason = stop, "STOP"
                    elif high >= target:
                        exit_reference, exit_reason = target, "TARGET"

                    if exit_reference is not None:
                        event = self._close_position(
                            connection, state, reference_price=exit_reference,
                            timestamp_ms=timestamp_ms, reason=str(exit_reason),
                        )
                        events.append(event)
                        intent = "SELL"
                        reason = f"Saída PAPER por {exit_reason}."
                    else:
                        runner_result = self.runner(five, state.get("runner_state"))
                        state["runner_state"] = runner_result.get("state", state.get("runner_state"))
                        if runner_result.get("decision") == "SELL" and runner_result.get("ready") is True:
                            events.append(self._close_position(
                                connection, state, reference_price=close,
                                timestamp_ms=timestamp_ms, reason="PROFIT_RUNNER_REVERSAL",
                            ))
                            intent = "SELL"
                            reason = str(runner_result.get("reason", "Reversão confirmada pelo Profit Runner."))
                        else:
                            reason = str(runner_result.get("reason", "Posição PAPER em acompanhamento."))
                elif state.get("pending_entry") is None and not pending_processed:
                    analysis = self.analyzer(five, fifteen, daily)
                    decision = evaluate_paper_intent(
                        five, has_position=False, entry_analysis=analysis
                    )
                    intent = str(decision["intent"])
                    reason = str(decision["reason"])
                    if intent == "BUY" and decision.get("execution_allowed") is True:
                        entry = decision["entry"]
                        state["pending_entry"] = {
                            "signal_time_ms": timestamp_ms,
                            "entry_price": float(entry["entry_price"]),
                            "stop_price": float(entry["stop_price"]),
                            "target_price": float(entry["target_price"]),
                            "setup_type": entry.get("setup_type"),
                        }
                        events.append({
                            "type": "ENTRY_QUEUED",
                            "signal_time_ms": timestamp_ms,
                            "setup_type": entry.get("setup_type"),
                            "entry_price_reference": float(entry["entry_price"]),
                            "stop_price": float(entry["stop_price"]),
                            "target_price": float(entry["target_price"]),
                        })
                    else:
                        intent = "HOLD"

                state["last_processed_bar_open_time_ms"] = timestamp_ms
                payload = {
                    "intent": intent,
                    "reason": reason,
                    "duplicate": False,
                    "bar_open_time_ms": timestamp_ms,
                    "events": events,
                    "analysis": analysis,
                }
                connection.execute(
                    "INSERT INTO paper_decisions (bar_open_time_ms, intent, reason, payload) "
                    "VALUES (?, ?, ?, ?)",
                    (timestamp_ms, intent, reason, _json(payload)),
                )
                self._write_state(connection, state)
                connection.commit()
                return payload
            except Exception:
                connection.rollback()
                raise

    def snapshot(self) -> dict[str, Any]:
        with self._connection() as connection:
            state = self._read_state(connection)
            rows = connection.execute(
                "SELECT payload FROM paper_trades ORDER BY id"
            ).fetchall()
            decisions = connection.execute(
                "SELECT payload FROM paper_decisions ORDER BY bar_open_time_ms"
            ).fetchall()
        return {
            **state,
            "trades": [json.loads(row["payload"]) for row in rows],
            "decisions": [json.loads(row["payload"]) for row in decisions],
        }
