"""Run fixed-rule PAPER walk-forward and frozen holdout on public Binance.US data.

Example:
  python run_paper_validation.py --days 180 --output paper-results-180d.json
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from paper_market_data import fetch_binanceus_btcusd_1m
from paper_validation import run_walk_forward_paper_validation


def _json_safe(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_json_safe(v) for v in value]
    if isinstance(value, float) and (value != value or value in (float("inf"), float("-inf"))):
        return "Infinity" if value > 0 else "-Infinity" if value < 0 else None
    return value


def main() -> int:
    parser = argparse.ArgumentParser(description="BTCUSD PAPER historical validation")
    parser.add_argument("--days", type=int, choices=(180, 365), required=True)
    parser.add_argument("--initial-usd", type=float, default=100.0)
    parser.add_argument("--initial-btc", type=float, default=0.0)
    parser.add_argument("--initial-btc-cost-basis-usd", type=float, default=None,
                        help="Total USD cost basis for pre-existing BTC inventory; required when --initial-btc is positive.")
    parser.add_argument("--buy-quote-usd", type=float, default=20.0)
    parser.add_argument("--fee-rate", type=float, default=0.0002)
    parser.add_argument("--slippage-rate", type=float, default=0.0005)
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args()

    candles = fetch_binanceus_btcusd_1m(days=args.days)
    if not candles:
        raise SystemExit("No completed BTCUSD candles returned by Binance.US.")
    report = run_walk_forward_paper_validation(
        candles,
        initial_usd=args.initial_usd,
        initial_btc=args.initial_btc,
        initial_btc_cost_basis_usd=args.initial_btc_cost_basis_usd,
        buy_quote_usd=args.buy_quote_usd,
        fee_rate=args.fee_rate,
        slippage_rate=args.slippage_rate,
    )
    report["data"] = {
        "exchange": "Binance.US",
        "symbol": "BTCUSD",
        "interval": "1m",
        "requested_days": args.days,
        "returned_candles": len(candles),
        "first_timestamp": candles[0]["timestamp"],
        "last_timestamp": candles[-1]["timestamp"],
        "credentials_used": False,
        "orders_submitted": False,
    }
    rendered = json.dumps(_json_safe(report), indent=2, sort_keys=True)
    if args.output:
        args.output.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    return 0 if report.get("status") == "COMPLETED" else 2


if __name__ == "__main__":
    raise SystemExit(main())
