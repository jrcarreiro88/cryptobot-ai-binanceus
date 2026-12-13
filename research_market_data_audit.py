"""Research-only Binance.US market-data coverage audit; never places orders."""
from __future__ import annotations

import argparse
import json
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

BASE = "https://api.binance.us"
DAY_MS = 86_400_000
SYMBOLS = ("BTCUSD", "BTCUSD4", "BTCUSDT")
INTERVALS = ("1d", "15m")


def utc_date(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat()


def fetch_exchange_info(session: requests.Session) -> dict:
    response = session.get(f"{BASE}/api/v3/exchangeInfo", timeout=30)
    response.raise_for_status()
    data = response.json()
    by_symbol = {item["symbol"]: item for item in data.get("symbols", [])}
    return {
        symbol: ({
            "listed": True,
            "status": by_symbol[symbol].get("status"),
            "baseAsset": by_symbol[symbol].get("baseAsset"),
            "quoteAsset": by_symbol[symbol].get("quoteAsset"),
            "isSpotTradingAllowed": by_symbol[symbol].get("isSpotTradingAllowed"),
            "quoteOrderQtyMarketAllowed": by_symbol[symbol].get("quoteOrderQtyMarketAllowed"),
        } if symbol in by_symbol else {"listed": False})
        for symbol in SYMBOLS
    }


def fetch_klines(session: requests.Session, symbol: str, interval: str,
                 start_ms: int, end_ms: int) -> dict:
    cursor = start_ms
    rows: dict[int, list] = {}
    errors = []
    while cursor < end_ms:
        try:
            response = session.get(
                f"{BASE}/api/v3/klines",
                params={"symbol": symbol, "interval": interval,
                        "startTime": cursor, "endTime": end_ms, "limit": 1000},
                timeout=30,
            )
            if response.status_code >= 400:
                errors.append({"status": response.status_code, "body": response.text[:500]})
                break
            batch = response.json()
            if not isinstance(batch, list) or not batch:
                break
            for row in batch:
                rows[int(row[0])] = row
            step = DAY_MS if interval == "1d" else 15 * 60 * 1000
            next_cursor = int(batch[-1][0]) + step
            if next_cursor <= cursor:
                errors.append({"error": "pagination did not advance"})
                break
            cursor = next_cursor
            if len(batch) < 1000:
                break
            time.sleep(0.10)
        except requests.RequestException as exc:
            errors.append({"error": str(exc)})
            break

    timestamps = sorted(rows)
    step = DAY_MS if interval == "1d" else 15 * 60 * 1000
    gaps = []
    for prev, cur in zip(timestamps, timestamps[1:]):
        missing = round((cur - prev) / step) - 1
        if missing > 0:
            gaps.append({
                "after_utc": utc_date(prev),
                "before_utc": utc_date(cur),
                "missing_candles": missing,
            })
    return {
        "symbol": symbol,
        "interval": interval,
        "candles": len(timestamps),
        "first_open_utc": utc_date(timestamps[0]) if timestamps else None,
        "last_open_utc": utc_date(timestamps[-1]) if timestamps else None,
        "gaps": gaps,
        "errors": errors,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--daily-start", default="2019-01-01")
    parser.add_argument("--intraday-days", type=int, default=30)
    parser.add_argument("--out", default="market-data-audit")
    args = parser.parse_args()

    start = int(datetime.strptime(args.daily_start, "%Y-%m-%d").replace(
        tzinfo=timezone.utc).timestamp() * 1000)
    now = int(time.time() * 1000)
    intraday_start = now - args.intraday_days * DAY_MS
    session = requests.Session()
    session.headers.update({"User-Agent": "CryptoBot-Research-MarketData-Audit/1.0"})

    report = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "source": BASE,
        "scope": "public market data only; no API keys; no account access; no orders",
        "exchange_info": fetch_exchange_info(session),
        "coverage": [],
    }
    for symbol in SYMBOLS:
        report["coverage"].append(fetch_klines(session, symbol, "1d", start, now))
        report["coverage"].append(fetch_klines(session, symbol, "15m", intraday_start, now))

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "market_data_audit.json").write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
