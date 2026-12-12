"""Walk-forward daily BTC/USD trend-momentum backtest; research only, no orders."""
from __future__ import annotations

import argparse
import csv
import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests

from momentum_strategy import ATR_MULTIPLE, signal, size_position

BASE = "https://api.binance.us"
DAY_MS = 86_400_000


def fetch_daily(days: int) -> list[list[float]]:
    end = int(time.time() * 1000)
    start = end - days * DAY_MS
    cursor = start
    rows: list[list[float]] = []
    while cursor < end:
        response = requests.get(
            BASE + "/api/v3/klines",
            params={"symbol": "BTCUSD", "interval": "1d", "startTime": cursor, "endTime": end, "limit": 1000},
            timeout=30,
        )
        response.raise_for_status()
        batch = response.json()
        if not batch:
            break
        rows.extend([[int(x[0]), float(x[1]), float(x[2]), float(x[3]), float(x[4]), float(x[5])] for x in batch])
        next_cursor = int(batch[-1][0]) + DAY_MS
        if next_cursor <= cursor:
            raise RuntimeError("Historical pagination did not advance.")
        cursor = next_cursor
        if len(batch) < 1000:
            break
        time.sleep(0.08)
    return [c for c in rows if c[0] + DAY_MS <= end]


def run(candles: list[list[float]], fee: float = 0.001, slippage: float = 0.001,
        max_order: float = 15.0, max_risk: float = 0.50, max_exposure: float = 20.0,
        min_order: float = 1.0) -> dict[str, Any]:
    cash = max_exposure
    qty = 0.0
    entry_price = 0.0
    entry_fee = 0.0
    stop = 0.0
    peak_close = 0.0
    pending = "HOLD"
    trades: list[dict[str, Any]] = []
    equity_curve = [cash]
    position_meta: dict[str, Any] = {}

    for i in range(1, len(candles)):
        bar = candles[i]
        open_price, high, low, close = map(float, bar[1:5])
        day = datetime.fromtimestamp(bar[0] / 1000, tz=timezone.utc).date().isoformat()

        if pending == "EXIT" and qty > 0:
            fill = open_price * (1 - slippage)
            proceeds = qty * fill
            exit_fee = proceeds * fee
            cash += proceeds - exit_fee
            gross = (fill - entry_price) * qty
            net = gross - entry_fee - exit_fee
            trades.append({**position_meta, "exit_date": day, "exit_price": fill,
                           "exit_fee": exit_fee, "net_pnl": net, "exit_reason": "trend_or_momentum"})
            qty = 0.0
            pending = "HOLD"
            position_meta = {}

        if qty > 0:
            if open_price <= stop:
                fill = open_price * (1 - slippage)
                reason = "gap_stop"
            elif low <= stop:
                fill = stop * (1 - slippage)
                reason = "atr_trailing_stop"
            else:
                fill = 0.0
                reason = ""
            if fill > 0:
                proceeds = qty * fill
                exit_fee = proceeds * fee
                cash += proceeds - exit_fee
                gross = (fill - entry_price) * qty
                net = gross - entry_fee - exit_fee
                trades.append({**position_meta, "exit_date": day, "exit_price": fill,
                               "exit_fee": exit_fee, "net_pnl": net, "exit_reason": reason})
                qty = 0.0
                pending = "HOLD"
                position_meta = {}

        history = candles[max(0, i - 260):i]
        if len(history) >= 101:
            decision = signal(history)
            if qty > 0:
                peak_close = max(peak_close, close)
                atr20 = float(decision.get("atr20") or 0)
                if atr20 > 0:
                    stop = max(stop, peak_close - ATR_MULTIPLE * atr20)
                if decision["action"] == "EXIT":
                    pending = "EXIT"
            elif pending != "EXIT" and decision["action"] == "BUY":
                atr20 = float(decision["atr20"])
                notional = size_position(close, atr20, max_order, max_risk, max_exposure)
                notional = min(notional, cash / (1 + fee))
                if notional >= min_order:
                    pending = "BUY"
                    position_meta = {"signal_date": datetime.fromtimestamp(history[-1][0] / 1000, tz=timezone.utc).date().isoformat(),
                                     "signal_reason": decision["reason"], "momentum_28d": decision["momentum_28d"],
                                     "notional": notional, "risk_budget": max_risk}
        if pending == "BUY" and qty == 0:
            fill = open_price * (1 + slippage)
            notional = float(position_meta["notional"])
            qty = notional / fill
            entry_price = fill
            entry_fee = notional * fee
            cash -= notional + entry_fee
            stop = fill - ATR_MULTIPLE * float(signal(history)["atr20"])
            peak_close = fill
            position_meta.update({"entry_date": day, "entry_price": fill, "entry_fee": entry_fee,
                                  "quantity": qty, "initial_stop": stop})
            pending = "HOLD"

        equity_curve.append(cash + qty * close)

    if qty > 0:
        last = candles[-1]
        fill = float(last[4]) * (1 - slippage)
        proceeds = qty * fill
        exit_fee = proceeds * fee
        cash += proceeds - exit_fee
        gross = (fill - entry_price) * qty
        net = gross - entry_fee - exit_fee
        trades.append({**position_meta, "exit_date": datetime.fromtimestamp(last[0] / 1000, tz=timezone.utc).date().isoformat(),
                       "exit_price": fill, "exit_fee": exit_fee, "net_pnl": net, "exit_reason": "end_of_data"})
        qty = 0.0
        equity_curve.append(cash)

    pnls = [float(t["net_pnl"]) for t in trades]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p < 0]
    peak = equity_curve[0]
    max_dd = 0.0
    for value in equity_curve:
        peak = max(peak, value)
        max_dd = max(max_dd, peak - value)
    return {
        "trades": len(trades), "win_rate": len(wins) / len(trades) if trades else 0.0,
        "net_pnl_usd": sum(pnls), "ending_equity_usd": equity_curve[-1],
        "profit_factor": sum(wins) / abs(sum(losses)) if losses else (float("inf") if wins else 0.0),
        "max_drawdown_usd": max_dd, "fees_and_slippage_included": True,
        "assumptions": {"fee_per_side": fee, "slippage_per_side": slippage, "max_order_usd": max_order,
                        "max_risk_usd": max_risk, "max_exposure_usd": max_exposure,
                        "min_order_usd": min_order, "no_leverage": True, "long_only": True,
                        "entry": "next daily open after completed-candle signal",
                        "stop": "3x ATR20 trailing, updated only after completed daily candle"},
        "trade_log": trades,
    }


def buy_and_hold(candles: list[list[float]], fee: float, slippage: float,
                 capital: float = 20.0) -> dict[str, float]:
    if len(candles) < 2:
        return {"net_pnl_usd": 0.0}
    buy = float(candles[0][1]) * (1 + slippage)
    notional = capital / (1 + fee)
    qty = notional / buy
    sell = float(candles[-1][4]) * (1 - slippage)
    net = qty * sell * (1 - fee) - capital
    return {"net_pnl_usd": net, "return_pct": net / capital * 100}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--days", type=int, default=1825)
    parser.add_argument("--fee", type=float, default=0.001, help="fee per side; default 0.10 percent")
    parser.add_argument("--slippage-bps", type=float, default=10.0)
    parser.add_argument("--out", default="momentum-backtest")
    args = parser.parse_args()
    candles = fetch_daily(args.days)
    result = run(candles, args.fee, args.slippage_bps / 10000)
    benchmark = buy_and_hold(candles, args.fee, args.slippage_bps / 10000)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    summary = {k: v for k, v in result.items() if k != "trade_log"}
    summary["buy_and_hold"] = benchmark
    summary["candles"] = len(candles)
    (out / "summary.json").write_text(json.dumps(summary, indent=2))
    with (out / "trades.csv").open("w", newline="") as handle:
        if result["trade_log"]:
            writer = csv.DictWriter(handle, fieldnames=result["trade_log"][0].keys())
            writer.writeheader()
            writer.writerows(result["trade_log"])
    print(json.dumps(summary, indent=2))
    if result["trades"] < 30:
        print("WARNING: fewer than 30 trades; statistical evidence is weak; do not enable live trading.")


if __name__ == "__main__":
    main()
