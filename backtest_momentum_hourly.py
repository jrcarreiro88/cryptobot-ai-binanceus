"""Walk-forward hourly BTC/USD trend-momentum backtest; research only, no orders."""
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
HOUR_MS = 3_600_000


def fetch_hourly(days: int) -> list[list[float]]:
    end = int(time.time() * 1000)
    start = end - days * 86_400_000
    cursor = start
    rows: list[list[float]] = []
    while cursor < end:
        response = requests.get(
            BASE + "/api/v3/klines",
            params={"symbol": "BTCUSD", "interval": "1h", "startTime": cursor, "endTime": end, "limit": 1000},
            timeout=30,
        )
        response.raise_for_status()
        batch = response.json()
        if not batch:
            break
        rows.extend([[int(x[0]), float(x[1]), float(x[2]), float(x[3]), float(x[4]), float(x[5])] for x in batch])
        next_cursor = int(batch[-1][0]) + HOUR_MS
        if next_cursor <= cursor:
            raise RuntimeError("Historical pagination did not advance.")
        cursor = next_cursor
        if len(batch) < 1000:
            break
        time.sleep(0.08)
    return [c for c in rows if c[0] + HOUR_MS <= end]


def run(candles: list[list[float]], fee: float = 0.001, slippage: float = 0.001,
        max_order: float = 15.0, max_risk: float = 0.50, max_exposure: float = 20.0,
        min_order: float = 1.0, start_index: int = 101,
        end_index: int | None = None) -> dict[str, Any]:
    """Signal on close i-1, execute at open i; never use a candle before it closes."""
    end_index = min(end_index if end_index is not None else len(candles), len(candles))
    start_index = max(1, start_index)
    cash = max_exposure
    qty = 0.0
    entry_price = 0.0
    entry_fee = 0.0
    stop = 0.0
    peak_high = 0.0
    pending_exit = False
    trades: list[dict[str, Any]] = []
    equity_curve = [cash]
    position_meta: dict[str, Any] = {}

    def close_position(fill: float, day: str, reason: str) -> None:
        nonlocal cash, qty, pending_exit, position_meta
        proceeds = qty * fill
        exit_fee = proceeds * fee
        cash += proceeds - exit_fee
        gross = (fill - entry_price) * qty
        net = gross - entry_fee - exit_fee
        trades.append({**position_meta, "exit_date": day, "exit_price": fill,
                       "exit_fee": exit_fee, "net_pnl": net, "exit_reason": reason})
        qty = 0.0
        pending_exit = False
        position_meta = {}

    for i in range(start_index, end_index):
        bar = candles[i]
        open_price, high, low, close = map(float, bar[1:5])
        day = datetime.fromtimestamp(bar[0] / 1000, tz=timezone.utc).date().isoformat()
        exited_today = False

        # A close-based exit from yesterday is executed at today's open.
        if qty > 0 and pending_exit:
            close_position(open_price * (1 - slippage), day, "trend_or_momentum_next_open")
            exited_today = True

        # Protective stop was calculated using information available before this bar.
        if qty > 0 and not exited_today:
            if open_price <= stop:
                close_position(open_price * (1 - slippage), day, "gap_stop")
                exited_today = True
            elif low <= stop:
                close_position(stop * (1 - slippage), day, "atr_trailing_stop")
                exited_today = True

        # A BUY decision uses only candles that had closed before today's open.
        history = candles[max(0, i - 260):i]
        if qty == 0 and not exited_today and len(history) >= 101:
            decision = signal(history)
            if decision["action"] == "BUY":
                atr20 = float(decision["atr20"])
                notional = size_position(open_price, atr20, max_order, max_risk, max_exposure)
                notional = min(notional, cash / (1 + fee))
                if notional >= min_order:
                    fill = open_price * (1 + slippage)
                    qty = notional / fill
                    entry_price = fill
                    entry_fee = notional * fee
                    cash -= notional + entry_fee
                    stop = fill - ATR_MULTIPLE * atr20
                    peak_high = fill
                    position_meta = {
                        "signal_date": datetime.fromtimestamp(history[-1][0] / 1000, tz=timezone.utc).date().isoformat(),
                        "entry_date": day, "entry_price": fill, "entry_fee": entry_fee,
                        "quantity": qty, "notional": notional, "initial_stop": stop,
                        "momentum_28d": decision["momentum_28d"], "signal_reason": decision["reason"],
                    }
                    # The initial protective stop is active immediately after the entry fill.
                    if low <= stop:
                        close_position(stop * (1 - slippage), day, "entry_day_stop")
                        exited_today = True

        # Update trailing stop after this bar closes; it becomes active next day.
        if qty > 0:
            peak_high = max(peak_high, high)
            completed_history = candles[max(0, i - 259):i + 1]
            completed_decision = signal(completed_history)
            atr20 = float(completed_decision.get("atr20") or 0)
            if atr20 > 0:
                stop = max(stop, peak_high - ATR_MULTIPLE * atr20)
            if completed_decision["action"] == "EXIT":
                pending_exit = True

        equity_curve.append(cash + qty * close)

    if qty > 0:
        last = candles[end_index - 1]
        day = datetime.fromtimestamp(last[0] / 1000, tz=timezone.utc).date().isoformat()
        close_position(float(last[4]) * (1 - slippage), day, "end_of_data")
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
        "net_pnl_usd": sum(pnls), "ending_equity_usd": cash,
        "profit_factor": sum(wins) / abs(sum(losses)) if losses else (float("inf") if wins else 0.0),
        "max_drawdown_usd": max_dd,
        "assumptions": {"fee_per_side": fee, "slippage_per_side": slippage, "max_order_usd": max_order,
                        "max_risk_usd": max_risk, "max_exposure_usd": max_exposure,
                        "min_order_usd": min_order, "no_leverage": True, "long_only": True,
                        "entry": "next hourly open after prior completed hourly candle signal",
                        "stop": "3x ATR20 trailing, updated only after completed hourly candle"},
        "trade_log": trades,
    }


def buy_and_hold(candles: list[list[float]], fee: float, slippage: float,
                 capital: float = 20.0, start_index: int = 0,
                 end_index: int | None = None) -> dict[str, float]:
    end_index = min(end_index if end_index is not None else len(candles), len(candles))
    if end_index - start_index < 2:
        return {"net_pnl_usd": 0.0, "return_pct": 0.0}
    buy = float(candles[start_index][1]) * (1 + slippage)
    spend = capital / (1 + fee)
    qty = spend / buy
    sell = float(candles[end_index - 1][4]) * (1 - slippage)
    net = qty * sell * (1 - fee) - capital
    return {"net_pnl_usd": net, "return_pct": net / capital * 100}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--days", type=int, default=1825)
    parser.add_argument("--fee", type=float, default=0.001, help="fee per side; default 0.10 percent")
    parser.add_argument("--slippage-bps", type=float, default=10.0)
    parser.add_argument("--out", default="momentum-backtest")
    args = parser.parse_args()
    candles = fetch_hourly(args.days)
    result = run(candles, args.fee, args.slippage_bps / 10000)
    benchmark = buy_and_hold(candles, args.fee, args.slippage_bps / 10000)
    split = max(101, int(len(candles) * 0.70))
    oos = run(candles, args.fee, args.slippage_bps / 10000, start_index=split)
    oos_benchmark = buy_and_hold(candles, args.fee, args.slippage_bps / 10000, start_index=split)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    summary = {k: v for k, v in result.items() if k != "trade_log"}
    summary["buy_and_hold"] = benchmark
    summary["out_of_sample_last_30_percent"] = {k: v for k, v in oos.items() if k != "trade_log"}
    summary["out_of_sample_buy_and_hold"] = oos_benchmark
    summary["out_of_sample_start_index"] = split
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
