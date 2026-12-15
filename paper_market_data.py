"""Read-only public Binance.US 1m BTCUSD history adapter for PAPER research."""
from __future__ import annotations

import time
from typing import Any

import requests

BASE_URL = "https://api.binance.us"
INTERVAL_MS = 60_000
PAGE_LIMIT = 1000


def fetch_binanceus_btcusd_1m(
    *,
    days: int = 180,
    end_time_ms: int | None = None,
    session: Any = requests,
    sleep_seconds: float = 0.08,
) -> list[dict[str, Any]]:
    """Fetch completed BTCUSD 1m candles using public klines only.

    No API credentials are accepted or used. This adapter never calls private
    account, balance, or order endpoints.
    """
    if isinstance(days, bool) or not isinstance(days, int) or days < 1 or days > 3650:
        raise ValueError("days must be an integer from 1 through 3650")
    if end_time_ms is None:
        end_time_ms = int(time.time() * 1000)
    if isinstance(end_time_ms, bool) or not isinstance(end_time_ms, int) or end_time_ms <= 0:
        raise ValueError("end_time_ms must be a positive integer")
    start_time_ms = end_time_ms - days * 86_400_000
    cursor = start_time_ms
    raw: list[list[Any]] = []

    while cursor < end_time_ms:
        response = session.get(
            BASE_URL + "/api/v3/klines",
            params={
                "symbol": "BTCUSD",
                "interval": "1m",
                "startTime": cursor,
                "endTime": end_time_ms,
                "limit": PAGE_LIMIT,
            },
            timeout=30,
        )
        response.raise_for_status()
        batch = response.json()
        if not isinstance(batch, list):
            raise RuntimeError("Binance.US returned an invalid kline payload")
        if not batch:
            break
        raw.extend(batch)
        try:
            next_cursor = int(batch[-1][0]) + INTERVAL_MS
        except (TypeError, ValueError, IndexError) as exc:
            raise RuntimeError("Binance.US returned an invalid candle timestamp") from exc
        if next_cursor <= cursor:
            raise RuntimeError("Historical pagination did not advance")
        cursor = next_cursor
        if len(batch) < PAGE_LIMIT:
            break
        if sleep_seconds:
            time.sleep(sleep_seconds)

    # Binance kline timestamps are candle OPEN times. Exclude the candle that
    # is still open at end_time_ms; normalize and de-duplicate defensively.
    completed: dict[int, dict[str, Any]] = {}
    for item in raw:
        if not isinstance(item, (list, tuple)) or len(item) < 6:
            raise RuntimeError("Binance.US returned a malformed candle")
        timestamp = int(item[0])
        if timestamp < start_time_ms or timestamp + INTERVAL_MS > end_time_ms:
            continue
        completed[timestamp] = {
            "timestamp": timestamp,
            "open": float(item[1]),
            "high": float(item[2]),
            "low": float(item[3]),
            "close": float(item[4]),
            "volume": float(item[5]),
        }
    return [completed[key] for key in sorted(completed)]
