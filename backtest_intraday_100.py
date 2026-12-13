"""Research-only 15m BTC/USD mean-reversion backtest; never sends orders."""
from __future__ import annotations
import argparse, csv, json, math, time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
import requests

BASE = "https://api.binance.us"
INTERVAL_MS = 15 * 60 * 1000

def fetch_candles(days: int) -> list[list[float]]:
    end = int(time.time() * 1000)
    start = end - days * 86_400_000
    cursor, rows = start, []
    while cursor < end:
        resp = requests.get(BASE + "/api/v3/klines",
            params={"symbol":"BTCUSD","interval":"15m","startTime":cursor,"endTime":end,"limit":1000}, timeout=30)
        resp.raise_for_status()
        batch = resp.json()
        if not batch: break
        rows.extend([[int(x[0]), float(x[1]), float(x[2]), float(x[3]), float(x[4]), float(x[5])] for x in batch])
        nxt = int(batch[-1][0]) + INTERVAL_MS
        if nxt <= cursor: raise RuntimeError("Pagination did not advance")
        cursor = nxt
        if len(batch) < 1000: break
        time.sleep(0.08)
    return [x for x in rows if x[0] + INTERVAL_MS <= end]

def indicators(c: list[list[float]], i: int) -> dict[str, float] | None:
    if i < 30: return None
    closes = [x[4] for x in c[i-20:i]]
    mean = sum(closes)/20
    sd = math.sqrt(sum((x-mean)**2 for x in closes)/20)
    prev = c[i-1][4]
    gains, losses = [], []
    for j in range(i-14, i):
        d = c[j][4] - c[j-1][4]
        gains.append(max(d,0)); losses.append(max(-d,0))
    ag, al = sum(gains)/14, sum(losses)/14
    rsi = 100.0 if al == 0 else 100 - 100/(1 + ag/al)
    trs = []
    for j in range(i-14, i):
        h,l,pc = c[j][2],c[j][3],c[j-1][4]
        trs.append(max(h-l,abs(h-pc),abs(l-pc)))
    atr = sum(trs)/len(trs)
    # Directional movement / ADX approximation over the same 14 bars.
    plus, minus = [], []
    for j in range(i-14, i):
        up = c[j][2]-c[j-1][2]
        dn = c[j-1][3]-c[j][3]
        plus.append(up if up>dn and up>0 else 0.0)
        minus.append(dn if dn>up and dn>0 else 0.0)
    trsum = max(sum(trs), 1e-12)
    pdi, mdi = 100*sum(plus)/trsum, 100*sum(minus)/trsum
    dx = 100*abs(pdi-mdi)/max(pdi+mdi,1e-12)
    return {"mid":mean,"lower":mean-2*sd,"rsi":rsi,"atr":atr,"adx_proxy":dx}

def run(c: list[list[float]], fee: float, slip: float, max_order: float=15.0,
        max_exposure: float=20.0, risk: float=0.50) -> dict[str, Any]:
    cash=max_exposure; qty=0.0; entry=0.0; entry_fee=0.0; stop=0.0
    meta={}; trades=[]; pending_exit=False; reason=""
    equity=[cash]
    def close(fill: float, day: str, why: str):
        nonlocal cash,qty,pending_exit,meta
        proceeds=qty*fill; exit_fee=proceeds*fee
        cash += proceeds-exit_fee
        pnl=(fill-entry)*qty-entry_fee-exit_fee
        trades.append({**meta,"exit_date":day,"exit_price":fill,"net_pnl_usd":pnl,"exit_reason":why})
        qty=0.0; pending_exit=False; meta={}
    for i in range(31,len(c)):
        bar=c[i]; op,hi,lo,cl=bar[1:5]
        day=datetime.fromtimestamp(bar[0]/1000,tz=timezone.utc).isoformat()
        ind=indicators(c,i-1) # only information available before this candle
        exited=False
        if qty and pending_exit:
            close(op*(1-slip),day,reason); exited=True
        if qty and not exited:
            if op<=stop: close(op*(1-slip),day,"gap_stop"); exited=True
            elif lo<=stop: close(stop*(1-slip),day,"atr_stop"); exited=True
        if qty and not exited and ind:
            # Exit decision from the previous completed bar; execute at this open.
            if ind["mid"]>0 and c[i-1][4]>=ind["mid"]:
                close(op*(1-slip),day,"mean_reversion_target"); exited=True
            elif i-int(meta["entry_index"])>=32:
                close(op*(1-slip),day,"time_exit"); exited=True
        if qty==0 and not exited and ind and ind["adx_proxy"]<25 and ind["rsi"]<35 and c[i-1][4]<ind["lower"] and ind["atr"]>0:
            risk_fraction=1.5*ind["atr"]/op
            notional=min(max_order,max_exposure,risk/max(risk_fraction,1e-12),cash/(1+fee))
            if notional>=1:
                fill=op*(1+slip); qty=notional/fill; entry=fill; entry_fee=notional*fee
                cash-=notional+entry_fee; stop=fill-1.5*ind["atr"]
                meta={"entry_date":day,"entry_price":fill,"notional_usd":notional,
                      "entry_index":i,"rsi_at_signal":ind["rsi"],"adx_proxy_at_signal":ind["adx_proxy"]}
                if lo<=stop: close(stop*(1-slip),day,"entry_bar_stop"); exited=True
        equity.append(cash+qty*cl)
    if qty:
        last=c[-1]; close(last[4]*(1-slip),datetime.fromtimestamp(last[0]/1000,tz=timezone.utc).isoformat(),"end_of_test")
        equity.append(cash)
    wins=[t["net_pnl_usd"] for t in trades if t["net_pnl_usd"]>0]
    losses=[t["net_pnl_usd"] for t in trades if t["net_pnl_usd"]<0]
    peak=equity[0]; dd=0.0
    for v in equity: peak=max(peak,v); dd=max(dd,peak-v)
    return {"candles":len(c),"trades":len(trades),"wins":len(wins),"losses":len(losses),
      "win_rate_pct":100*len(wins)/len(trades) if trades else 0,
      "net_profit_usd":sum(t["net_pnl_usd"] for t in trades),"ending_equity_usd":cash,
      "profit_factor":sum(wins)/abs(sum(losses)) if losses else (float("inf") if wins else 0),
      "max_drawdown_usd":dd,"fee_per_side":fee,"slippage_per_side":slip,
      "limits":{"max_order_usd":max_order,"max_exposure_usd":max_exposure,"risk_budget_usd":risk},
      "trade_log":trades}

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--days",type=int,default=365); p.add_argument("--fee",type=float,default=.001)
    p.add_argument("--slippage-bps",type=float,default=10); p.add_argument("--out",default="intraday-100")
    a=p.parse_args()
    candles=fetch_candles(a.days)
    result=run(candles,a.fee,a.slippage_bps/10000)
    out=Path(a.out); out.mkdir(parents=True,exist_ok=True)
    summary={k:v for k,v in result.items() if k!="trade_log"}
    summary["target_100_trades_reached"]=result["trades"]>=100
    (out/"summary.json").write_text(json.dumps(summary,indent=2))
    with (out/"trades.csv").open("w",newline="") as f:
        if result["trade_log"]:
            w=csv.DictWriter(f,fieldnames=result["trade_log"][0].keys()); w.writeheader(); w.writerows(result["trade_log"])
    print(json.dumps(summary,indent=2))
    if result["trades"]<100: print("TARGET NOT REACHED: do not loosen rules merely to force 100 trades.")
if __name__=="__main__": main()
