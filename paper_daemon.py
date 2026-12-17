"""Standalone continuous PAPER runner using public Binance.US market data only.

Run with: python paper_daemon.py
No API key, account permission, order endpoint, or production worker is used.
"""
from __future__ import annotations

import argparse
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any

import requests

from paper_engine import PaperEngine


API_BASE = os.getenv("BINANCEUS_API_BASE", "https://api.binance.us").rstrip("/")
SYMBOL = os.getenv("BINANCEUS_SYMBOL", "BTCUSD").upper()
INTERVAL_MS = {"5m": 300_000, "15m": 900_000, "1d": 86_400_000}
log = logging.getLogger("btc-paper-daemon")


def fetch_closed_klines(
    interval: str,
    *,
    limit: int = 300,
    now_ms: int | None = None,
    base_url: str = API_BASE,
    symbol: str = SYMBOL,
) -> list[list[Any]]:
    """Fetch public OHLCV and exclude the still-forming candle."""
    if interval not in INTERVAL_MS:
        raise ValueError(f"Unsupported interval: {interval}")
    if not 1 <= int(limit) <= 1000:
        raise ValueError("limit precisa estar entre 1 e 1000.")
    current_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
    response = requests.get(
        f"{base_url.rstrip('/')}/api/v3/klines",
        params={"symbol": symbol, "interval": interval, "limit": int(limit)},
        timeout=(5, 20),
    )
    response.raise_for_status()
    rows = response.json()
    if not isinstance(rows, list):
        raise RuntimeError("Resposta pública de klines inválida.")
    completed: list[list[Any]] = []
    for row in rows:
        if not isinstance(row, (list, tuple)) or len(row) < 6:
            continue
        open_time = int(row[0])
        close_time = int(row[6]) if len(row) > 6 else open_time + INTERVAL_MS[interval] - 1
        if close_time <= current_ms:
            completed.append(list(row[:6]))
    return completed


class PaperDaemon:
    """Poll public candles and pass only completed bars to the SQLite engine."""

    def __init__(
        self,
        *,
        db_path: str | Path = "paper_engine.sqlite3",
        initial_equity: float = 10_000.0,
        fee_rate: float = 0.0002,
        slippage: float = 0.0005,
        position_fraction: float = 0.95,
        poll_seconds: float = 15.0,
        base_url: str = API_BASE,
        engine: PaperEngine | None = None,
    ) -> None:
        if poll_seconds < 1:
            raise ValueError("poll_seconds precisa ser >= 1.")
        self.poll_seconds = float(poll_seconds)
        self.base_url = base_url
        self.engine = engine or PaperEngine(
            db_path,
            initial_equity=initial_equity,
            fee_rate=fee_rate,
            slippage=slippage,
            position_fraction=position_fraction,
        )
        self._stop = threading.Event()

    def run_once(self) -> dict[str, Any]:
        candles_5m = fetch_closed_klines("5m", limit=288, base_url=self.base_url)
        candles_15m = fetch_closed_klines("15m", limit=96, base_url=self.base_url)
        candles_1d = fetch_closed_klines("1d", limit=100, base_url=self.base_url)
        return self.engine.process_closed_candles(candles_5m, candles_15m, candles_1d)

    def stop(self) -> None:
        self._stop.set()

    def run_forever(self) -> None:
        log.info("PAPER iniciado: %s, somente dados públicos, sem envio de ordens.", SYMBOL)
        while not self._stop.is_set():
            started = time.monotonic()
            try:
                result = self.run_once()
                if not result.get("duplicate"):
                    log.info(
                        "PAPER %s | candle=%s | reason=%s | events=%s",
                        result.get("intent"),
                        result.get("bar_open_time_ms"),
                        result.get("reason"),
                        [event.get("type") for event in result.get("events", [])],
                    )
            except (requests.RequestException, ValueError, RuntimeError):
                log.exception("Falha no ciclo PAPER; nenhuma ordem foi enviada.")
            elapsed = time.monotonic() - started
            self._stop.wait(max(0.0, self.poll_seconds - elapsed))


def main() -> None:
    parser = argparse.ArgumentParser(description="BTC/USD continuous PAPER engine (no live orders)")
    parser.add_argument("--db-path", default=os.getenv("PAPER_DB_PATH", "paper_engine.sqlite3"))
    parser.add_argument("--initial-equity", type=float, default=float(os.getenv("PAPER_INITIAL_EQUITY", "10000")))
    parser.add_argument("--fee-rate", type=float, default=float(os.getenv("PAPER_FEE_RATE", "0.0002")))
    parser.add_argument("--slippage", type=float, default=float(os.getenv("PAPER_SLIPPAGE", "0.0005")))
    parser.add_argument("--position-fraction", type=float, default=float(os.getenv("PAPER_POSITION_FRACTION", "0.95")))
    parser.add_argument("--poll-seconds", type=float, default=float(os.getenv("PAPER_POLL_SECONDS", "15")))
    parser.add_argument("--base-url", default=API_BASE)
    args = parser.parse_args()

    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    daemon = PaperDaemon(
        db_path=args.db_path,
        initial_equity=args.initial_equity,
        fee_rate=args.fee_rate,
        slippage=args.slippage,
        position_fraction=args.position_fraction,
        poll_seconds=args.poll_seconds,
        base_url=args.base_url,
    )
    try:
        daemon.run_forever()
    except KeyboardInterrupt:
        daemon.stop()
        log.info("PAPER interrompido pelo usuário.")


if __name__ == "__main__":
    main()
