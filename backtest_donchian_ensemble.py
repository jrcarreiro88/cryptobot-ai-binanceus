"""Research-only BTC/USD multi-horizon Donchian trend ensemble backtest."""
from __future__ import annotations
import argparse, csv, json, time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
import requests

BASE = "https://api.binance.us"
DAY_MS = 86_400_000
LOOKBACKS = (20, 55, 100, 150, 200)
ATR_PERIOD = 20

def fetch_daily(days: int) -> list[list[float]]:
    end = int(time.time() * 1000)
    start = end - days * DAY_MS
    cursor, rows = start, []
    while cursor < end:
        r = requests.get(BASE + "/api/v3/klines", params={
            "symbol": "BTCUSD", "interval": "1d", "startTime": cursor,
            "endTime": end, "limit": 1000}, timeout=30)
        r.raise_for_status()
        batch = r.json()
        if not batch:
            break
        rows.extend([[int(x[0]), float(x[1]), float(x[2]), float(x[3]),
                      float(x[4]), float(x[5])] for x in batch])
        next_cursor = int(batch[-1][0]) + DAY_MS
        if next_cursor <= cursor:
            raise RuntimeError("Historical pagination did not advance")
        cursor = next_cursor
        if len(batch) < 1000:
            break
        time.sleep(0.08)
    unique = {row[0]: row for row in rows}
    return [unique[k] for k in sorted(unique) if k + DAY_MS <= end]

def atr(candles: list[list[float]], period: int = ATR_PERIOD) -> float:
    if len(candles) < period + 1:
        return 0.0
    tr = []
    for j in range(1, len(candles)):
        high, low, prev = candles[j][2], candles[j][3], candles[j-1][4]
        tr.append(max(high-low, abs(high-prev), abs(low-prev)))
    value = sum(tr[:period]) / period
    for x in tr[period:]:
        value = (value * (period-1) + x) / period
    return value

def update_models(history: list[list[float]], active: list[bool],
                  stops: list[float]) -> tuple[list[bool], list[float]]:
    """Called after a candle closes; all calculations use history ending at that close."""
    close = history[-1][4]
    for j, n in enumerate(LOOKBACKS):
        window = history[-n:]
        if len(window) < n:
            continue
        channel_high = max(x[4] for x in window)
        channel_low = min(x[3] for x in window)
        midpoint = (channel_high + channel_low) / 2.0
        if not active[j] and close >= channel_high:
            active[j] = True
            stops[j] = midpoint
        elif active[j]:
            stops[j] = max(stops[j], midpoint)
            if close < stops[j]:
                active[j] = False
                stops[j] = 0.0
    return active, stops

def run(candles: list[list[float]], fee: float = 0.001, slippage: float = 0.001,
        initial_cash: float = 20.0, max_order: float = 15.0,
        max_exposure: float = 20.0, risk_budget: float = 0.50,
        rebalance_threshold: float = 0.20) -> dict[str, Any]:
    if len(candles) < max(LOOKBACKS) + 2:
        raise ValueError(f"Need at least {max(LOOKBACKS)+2} completed daily candles")
    cash, qty = initial_cash, 0.0
    active, stops = [False]*len(LOOKBACKS), [0.0]*len(LOOKBACKS)
    equity_curve = [initial_cash]
    episodes, current_episode_start = [], None
    fills = []
    for i in range(max(LOOKBACKS), len(candles)):
        bar = candles[i]
        open_price, high, low, close = bar[1:5]
        # States were generated using the prior completed candle only.
        active_count = sum(active)
        if active_count:
            active_stops = [stops[j] for j in range(len(active)) if active[j] and stops[j] > 0]
            stop_ref = sum(active_stops)/len(active_stops) if active_stops else 0.0
            risk_fraction = max(0.0, (open_price-stop_ref)/open_price) if stop_ref else 0.0
            risk_notional = max_order if risk_fraction <= 0 else risk_budget/risk_fraction
            target = min(max_order * active_count/len(active), risk_notional, max_exposure)
        else:
            target = 0.0
        current_notional = qty * open_price
        delta = target - current_notional
        threshold_usd = max_order * rebalance_threshold
        should_rebalance = (target == 0 and qty > 0) or abs(delta) >= threshold_usd
        if should_rebalance:
            if delta > 0:
                spend = min(delta, cash/(1+fee))
                if spend >= 1.0:
                    fill = open_price * (1+slippage)
                    buy_qty = spend/fill
                    cash -= spend + spend*fee
                    qty += buy_qty
                    fills.append({"time": datetime.fromtimestamp(bar[0]/1000, timezone.utc).isoformat(),
                                  "side":"BUY","notional":spend,"price":fill})
                    if current_episode_start is None:
                        current_episode_start = cash + qty*fill
            elif delta < 0 and qty > 0:
                sell_notional = min(abs(delta), current_notional)
                sell_qty = min(qty, sell_notional/open_price)
                fill = open_price * (1-slippage)
                proceeds = sell_qty*fill
                cash += proceeds - proceeds*fee
                qty -= sell_qty
                fills.append({"time": datetime.fromtimestamp(bar[0]/1000, timezone.utc).isoformat(),
                              "side":"SELL","notional":sell_qty*fill,"price":fill})
                if qty <= 1e-12:
                    qty = 0.0
                    if current_episode_start is not None:
                        episodes.append(cash-current_episode_start)
                        current_episode_start = None
        # Signal for the next session is calculated only after this candle closes.
        hist = candles[max(0, i-max(LOOKBACKS)+1):i+1]
        active, stops = update_models(hist, active, stops)
        equity_curve.append(cash + qty*close)
    # Liquidate at final close for comparable realized P&L.
    if qty > 0:
        last = candles[-1]
        fill = last[4]*(1-slippage)
        proceeds = qty*fill
        cash += proceeds - proceeds*fee
        fills.append({"time": datetime.fromtimestamp(last[0]/1000, timezone.utc).isoformat(),
                      "side":"FINAL_SELL","notional":proceeds,"price":fill})
        qty = 0.0
        if current_episode_start is not None:
            episodes.append(cash-current_episode_start)
        equity_curve.append(cash)
    peak, max_dd = initial_cash, 0.0
    for value in equity_curve:
        peak = max(peak, value)
        max_dd = max(max_dd, peak-value)
    wins = [x for x in episodes if x > 0]
    losses = [x for x in episodes if x < 0]
    return {
        "candles": len(candles), "completed_round_trips": len(episodes),
        "winning_round_trips": len(wins), "losing_round_trips": len(losses),
        "win_rate": len(wins)/len(episodes) if episodes else 0.0,
        "net_pnl_usd": cash-initial_cash, "ending_equity_usd": cash,
        "profit_factor": sum(wins)/abs(sum(losses)) if losses else (float("inf") if wins else 0.0),
        "max_drawdown_usd": max_dd, "fills": len(fills),
        "assumptions": {"symbol":"BTCUSD","interval":"1d","lookbacks":LOOKBACKS,
            "fee_per_side":fee,"slippage_per_side":slippage,"initial_cash_usd":initial_cash,
            "max_order_usd":max_order,"max_exposure_usd":max_exposure,
            "risk_budget_usd":risk_budget,"rebalance_threshold_fraction":rebalance_threshold,
            "execution":"signals on completed daily close; rebalance at next daily open",
            "leverage":False,"shorting":False},
        "round_trip_pnl":episodes,"fill_log":fills,
    }

def buy_hold(candles: list[list[float]], fee: float, slippage: float,
             capital: float=20.0) -> float:
    buy = candles[0][1]*(1+slippage)
    qty = (capital/(1+fee))/buy
    sell = candles[-1][4]*(1-slippage)
    return qty*sell*(1-fee)-capital

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--days",type=int,default=3650)
    p.add_argument("--fee",type=float,default=0.001)
    p.add_argument("--slippage-bps",type=float,default=10.0)
    p.add_argument("--out",default="donchian-ensemble")
    a=p.parse_args()
    candles=fetch_daily(a.days)
    result=run(candles,a.fee,a.slippage_bps/10000)
    result["buy_and_hold_net_pnl_usd"]=buy_hold(candles,a.fee,a.slippage_bps/10000)
    out=Path(a.out); out.mkdir(parents=True,exist_ok=True)
    summary={k:v for k,v in result.items() if k not in ("fill_log","round_trip_pnl")}
    (out/"summary.json").write_text(json.dumps(summary,indent=2,allow_nan=True))
    (out/"round_trips.json").write_text(json.dumps(result["round_trip_pnl"],indent=2))
    with (out/"fills.csv").open("w",newline="") as f:
        rows=result["fill_log"]
        if rows:
            w=csv.DictWriter(f,fieldnames=rows[0].keys()); w.writeheader(); w.writerows(rows)
    print(json.dumps(summary,indent=2,allow_nan=True))
    if result["completed_round_trips"] < 100:
        print("NOTE: fewer than 100 completed round trips; no trades were fabricated.")

if __name__=="__main__":
    main()
