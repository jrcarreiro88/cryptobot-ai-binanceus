"""Walk-forward historical backtest for the intraday BTC/USD spot strategy.

Downloads public Binance.US candles. No credentials and no orders are used.
Conservative assumptions: taker fee both sides and configurable slippage both sides.
"""
from __future__ import annotations
import argparse, csv, json, time
from datetime import datetime, timezone
from pathlib import Path
import requests
from neo_wilder_strategy import analyze

BASE="https://api.binance.us"
INTERVAL_MS={"5m":300_000,"15m":900_000,"1d":86_400_000}


def fetch_history(interval: str, days: int) -> list[list[float]]:
    end=int(time.time()*1000)
    start=end-days*INTERVAL_MS["1d"]
    rows=[]; cursor=start
    while cursor<end:
        r=requests.get(BASE+"/api/v3/klines",params={"symbol":"BTCUSD","interval":interval,
                         "startTime":cursor,"endTime":end,"limit":1000},timeout=30)
        r.raise_for_status()
        batch=r.json()
        if not batch: break
        rows.extend([[int(x[0]),float(x[1]),float(x[2]),float(x[3]),float(x[4]),float(x[5])] for x in batch])
        next_cursor=int(batch[-1][0])+INTERVAL_MS[interval]
        if next_cursor<=cursor: raise RuntimeError("Paginação histórica não avançou.")
        cursor=next_cursor
        if len(batch)<1000: break
        time.sleep(0.08)
    # Exclude any candle that was still open at the time of download.
    return [x for x in rows if x[0]+INTERVAL_MS[interval] <= end]


def run_backtest(c5,c15,c1d,fee_rate=0.0002,slippage=0.0005,notional_cap=15.0,risk_cap=0.50):
    trades=[]; position=None; traded_days=set(); p15=0; p1d=0
    for i in range(1,len(c5)-1):
        candle=c5[i]; close_time=candle[0]+INTERVAL_MS["5m"]
        while p15<len(c15) and c15[p15][0]+INTERVAL_MS["15m"]<=close_time: p15+=1
        while p1d<len(c1d) and c1d[p1d][0]+INTERVAL_MS["1d"]<=close_time: p1d+=1
        hist5=c5[max(0,i-299):i+1]
        hist15=c15[max(0,p15-120):p15]
        hist1d=c1d[max(0,p1d-100):p1d]
        day=datetime.fromtimestamp(candle[0]/1000,tz=timezone.utc).date().isoformat()

        if position:
            low,high=float(candle[3]),float(candle[2])
            exit_price=None; reason=None
            if float(candle[1])<=position["stop"]:
                exit_price=float(candle[1])*(1-slippage);reason="STOP_GAP"
            elif float(candle[1])>=position["target"]:
                exit_price=position["target"]*(1-slippage);reason="TARGET_GAP"
            elif low<=position["stop"] and high>=position["target"]:
                exit_price=position["stop"]*(1-slippage);reason="BOTH_TOUCHED_STOP_FIRST"
            elif low<=position["stop"]:
                exit_price=position["stop"]*(1-slippage);reason="STOP"
            elif high>=position["target"]:
                exit_price=position["target"]*(1-slippage);reason="TARGET"
            if exit_price is not None:
                gross=(exit_price-position["entry"])*position["qty"]
                exit_fee=exit_price*position["qty"]*fee_rate
                net=gross-position["entry_fee"]-exit_fee
                trades.append({**position,"exit_time":datetime.fromtimestamp(candle[0]/1000,tz=timezone.utc).isoformat(),
                               "exit_price":exit_price,"exit_reason":reason,"gross_pnl":gross,
                               "exit_fee":exit_fee,"net_pnl":net})
                position=None
            continue

        if day in traded_days or len(hist5)<30 or len(hist15)<40 or len(hist1d)<51: continue
        signal=analyze(hist5,hist15,hist1d)
        if signal.get("signal")!="BUY": continue
        next_bar=c5[i+1]
        entry=float(next_bar[1])*(1+slippage)
        stop=float(signal["stop_price"]);target=float(signal["target_price"])
        risk_fraction=(entry-stop)/entry if entry>stop else 0
        if risk_fraction<=0: continue
        size=min(notional_cap,risk_cap/risk_fraction)
        if size<=0: continue
        qty=size/entry
        entry_fee=size*fee_rate
        position={"entry_time":datetime.fromtimestamp(next_bar[0]/1000,tz=timezone.utc).isoformat(),
                  "entry":entry,"stop":stop,"target":target,"qty":qty,"notional":size,
                  "entry_fee":entry_fee,"signal_score":signal.get("confluence_score"),
                  "required_score":signal.get("required_confluences"),"daily_bias":signal.get("daily_bias"),
                  "reward_risk":signal.get("reward_risk"),"setup_type":signal.get("setup_type")}
        traded_days.add(day)

    if position:
        last=c5[-1]; exit_price=float(last[4])*(1-slippage)
        gross=(exit_price-position["entry"])*position["qty"]
        exit_fee=exit_price*position["qty"]*fee_rate
        net=gross-position["entry_fee"]-exit_fee
        trades.append({**position,"exit_time":datetime.fromtimestamp(last[0]/1000,tz=timezone.utc).isoformat(),
                       "exit_price":exit_price,"exit_reason":"END_OF_DATA","gross_pnl":gross,
                       "exit_fee":exit_fee,"net_pnl":net})

    pnls=[float(t["net_pnl"]) for t in trades]
    wins=[x for x in pnls if x>0]; losses=[x for x in pnls if x<0]
    equity=peak=0.0; max_dd=0.0
    for x in pnls:
        equity+=x;peak=max(peak,equity);max_dd=max(max_dd,peak-equity)
    gross_profit=sum(wins);gross_loss=abs(sum(losses))
    return {"trades":len(trades),"win_rate":len(wins)/len(trades) if trades else 0,
            "net_pnl_usd":sum(pnls),"profit_factor":gross_profit/gross_loss if gross_loss else (float("inf") if gross_profit else 0),
            "max_drawdown_usd":max_dd,"fees_usd":sum(t["entry_fee"]+t["exit_fee"] for t in trades),
            "assumptions":{"fee_per_side":fee_rate,"slippage_per_side":slippage,
                           "max_notional_usd":notional_cap,"max_risk_usd":risk_cap,
                           "same_bar_stop_target":"stop first","one_entry_per_utc_day":True},
            "trade_log":trades}


def main():
    p=argparse.ArgumentParser()
    p.add_argument("--days",type=int,default=180)
    p.add_argument("--fee",type=float,default=0.0002,help="fee per side; default 0.02 percent")
    p.add_argument("--slippage-bps",type=float,default=5.0)
    p.add_argument("--out",default="backtest-results")
    a=p.parse_args()
    c5=fetch_history("5m",a.days);c15=fetch_history("15m",a.days);c1d=fetch_history("1d",a.days+100)
    result=run_backtest(c5,c15,c1d,a.fee,a.slippage_bps/10000)
    out=Path(a.out);out.mkdir(parents=True,exist_ok=True)
    (out/"summary.json").write_text(json.dumps({k:v for k,v in result.items() if k!="trade_log"},indent=2))
    with (out/"trades.csv").open("w",newline="") as f:
        rows=result["trade_log"]
        if rows:
            w=csv.DictWriter(f,fieldnames=rows[0].keys());w.writeheader();w.writerows(rows)
    print(json.dumps({k:v for k,v in result.items() if k!="trade_log"},indent=2))
    if result["trades"]<30:
        print("WARNING: fewer than 30 trades; evidence is weak and live execution must remain disabled.")

if __name__=="__main__": main()
