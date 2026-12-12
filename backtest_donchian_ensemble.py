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
        # Standard Donchian rule: compare the just-closed candle with the
        # preceding n candles, excluding the current candle from the channel.
        window = history[-(n+1):-1]
        if len(window) < n:
            continue
        channel_high = max(x[2] for x in window)
        channel_low = min(x[3] for x in window)
        midpoint = (channel_high + channel_low) / 2.0
        if not active[j] and close > channel_high:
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
        rebalance_threshold: float = 0.20,
        warmup_candles: list[list[float]] | None = None) -> dict[str, Any]:
    if len(candles) < 2:
        raise ValueError("Need at least two evaluation candles")
    warmup = warmup_candles or []
    if not warmup and len(candles) < max(LOOKBACKS) + 2:
        raise ValueError(f"Need at least {max(LOOKBACKS)+2} completed daily candles")
    cash, qty = initial_cash, 0.0
    active, stops = [False]*len(LOOKBACKS), [0.0]*len(LOOKBACKS)
    if warmup:
        for k in range(max(LOOKBACKS), len(warmup)):
            hist = warmup[max(0, k-max(LOOKBACKS)):k+1]
            active, stops = update_models(hist, active, stops)
        combined = warmup[-max(LOOKBACKS):]
    equity_curve = [initial_cash]
    episodes, current_episode_start = [], None
    fills = []
    first_eval = 0 if warmup else max(LOOKBACKS)
    for i in range(first_eval, len(candles)):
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
        hist = (combined + candles[:i+1])[-(max(LOOKBACKS)+1):] if warmup else candles[max(0, i-max(LOOKBACKS)):i+1]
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

def contiguous_blocks(candles: list[list[float]]) -> list[list[list[float]]]:
    """Split history at missing daily candles; never carry a strategy state across a gap."""
    if not candles:
        return []
    blocks, current = [], [candles[0]]
    for bar in candles[1:]:
        if bar[0] - current[-1][0] > int(1.5 * DAY_MS):
            blocks.append(current)
            current = [bar]
        else:
            current.append(bar)
    blocks.append(current)
    return blocks

def coverage_summary(candles: list[list[float]]) -> dict[str, Any]:
    gaps = []
    for prev, cur in zip(candles, candles[1:]):
        missing = round((cur[0] - prev[0]) / DAY_MS) - 1
        if missing > 0:
            gaps.append({
                "after": datetime.fromtimestamp(prev[0]/1000, timezone.utc).date().isoformat(),
                "before": datetime.fromtimestamp(cur[0]/1000, timezone.utc).date().isoformat(),
                "missing_daily_candles": missing
            })
    blocks = contiguous_blocks(candles)
    return {
        "first_candle": datetime.fromtimestamp(candles[0][0]/1000, timezone.utc).date().isoformat(),
        "last_candle": datetime.fromtimestamp(candles[-1][0]/1000, timezone.utc).date().isoformat(),
        "total_candles": len(candles),
        "contiguous_blocks": [{"candles":len(b),
            "start":datetime.fromtimestamp(b[0][0]/1000,timezone.utc).date().isoformat(),
            "end":datetime.fromtimestamp(b[-1][0]/1000,timezone.utc).date().isoformat()} for b in blocks],
        "gaps": gaps
    }

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--days",type=int,default=3650)
    p.add_argument("--fee",type=float,default=0.001)
    p.add_argument("--slippage-bps",type=float,default=10.0)
    p.add_argument("--out",default="donchian-ensemble")
    a=p.parse_args()
    candles=fetch_daily(a.days)
    cost_slippage=a.slippage_bps/10000
    result=run(candles,a.fee,cost_slippage)
    result["buy_and_hold_net_pnl_usd"]=buy_hold(candles,a.fee,cost_slippage)

    # Never carry model state across missing market-data days.
    blocks=contiguous_blocks(candles)
    latest_block=blocks[-1]
    if len(latest_block) < max(LOOKBACKS)+10:
        raise ValueError("Latest contiguous BTCUSD history is too short for a meaningful OOS split")
    split=int(len(latest_block)*0.70)
    train, test=latest_block[:split], latest_block[split:]
    if len(train) <= max(LOOKBACKS) or len(test) < 2:
        raise ValueError("Insufficient latest contiguous history for chronological OOS")
    oos=run(test,a.fee,cost_slippage,warmup_candles=train)
    oos["buy_and_hold_net_pnl_usd"]=buy_hold(test,a.fee,cost_slippage)
    oos["training_candles_for_state"]=len(train)
    oos["evaluation_start"]=datetime.fromtimestamp(test[0][0]/1000,timezone.utc).date().isoformat()
    oos["evaluation_end"]=datetime.fromtimestamp(test[-1][0]/1000,timezone.utc).date().isoformat()

    # Walk-forward windows inside each contiguous block only; reset after data gaps.
    annual=[]
    for block_id, block in enumerate(blocks, start=1):
        cursor=max(LOOKBACKS)+1
        while cursor < len(block):
            end=min(cursor+365,len(block))
            prior=block[:cursor]
            segment=block[cursor:end]
            if len(segment) >= 2:
                yr=run(segment,a.fee,cost_slippage,warmup_candles=prior)
                yr["buy_and_hold_net_pnl_usd"]=buy_hold(segment,a.fee,cost_slippage)
                yr["block_id"]=block_id
                yr["evaluation_start"]=datetime.fromtimestamp(segment[0][0]/1000,timezone.utc).date().isoformat()
                yr["evaluation_end"]=datetime.fromtimestamp(segment[-1][0]/1000,timezone.utc).date().isoformat()
                annual.append(yr)
            cursor=end
    coverage=coverage_summary(candles)

    out=Path(a.out); out.mkdir(parents=True,exist_ok=True)
    def save_summary(name, data):
        summary={k:v for k,v in data.items() if k not in ("fill_log","round_trip_pnl")}
        (out/name).write_text(json.dumps(summary,indent=2,allow_nan=True))
    save_summary("full_history.json",result)
    save_summary("out_of_sample_latest_contiguous_70_30.json",oos)
    (out/"data_coverage.json").write_text(json.dumps(coverage,indent=2))
    (out/"walk_forward_contiguous_blocks.json").write_text(json.dumps([
        {k:v for k,v in item.items() if k not in ("fill_log","round_trip_pnl")}
        for item in annual],indent=2,allow_nan=True))
    (out/"full_round_trips.json").write_text(json.dumps(result["round_trip_pnl"],indent=2))
    with (out/"full_fills.csv").open("w",newline="") as f:
        rows=result["fill_log"]
        if rows:
            w=csv.DictWriter(f,fieldnames=rows[0].keys()); w.writeheader(); w.writerows(rows)
    report={"data_coverage":coverage,
            "full_history":{k:v for k,v in result.items() if k not in ("fill_log","round_trip_pnl")},
            "out_of_sample_latest_contiguous_70_30":{k:v for k,v in oos.items() if k not in ("fill_log","round_trip_pnl")},
            "walk_forward_contiguous_blocks":[{k:v for k,v in item.items() if k not in ("fill_log","round_trip_pnl")} for item in annual]}
    print(json.dumps(report,indent=2,allow_nan=True))
    if result["completed_round_trips"] < 100:
        print("NOTE: fewer than 100 completed round trips; this daily strategy does not generate 100 completed trades in this sample. No trades were fabricated.")

if __name__=="__main__":
    main()
