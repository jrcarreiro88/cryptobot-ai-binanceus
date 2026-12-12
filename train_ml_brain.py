"""Download closed public Binance.US BTCUSD candles and train research ML model."""
from __future__ import annotations
import argparse,time,requests
from ml_brain import train_model
BASE="https://api.binance.us"; INTERVAL_MS=300_000

def fetch_closed_candles(days):
    end=int(time.time()*1000); cursor=end-days*86_400_000; rows=[]
    while cursor<end:
        response=requests.get(BASE+"/api/v3/klines",params={"symbol":"BTCUSD","interval":"5m","startTime":cursor,"endTime":end,"limit":1000},timeout=30); response.raise_for_status(); batch=response.json()
        if not batch: break
        rows.extend([[int(x[0]),float(x[1]),float(x[2]),float(x[3]),float(x[4]),float(x[5])] for x in batch])
        next_cursor=int(batch[-1][0])+INTERVAL_MS
        if next_cursor<=cursor: raise RuntimeError("Paginação de candles não avançou.")
        cursor=next_cursor
        if len(batch)<1000: break
        time.sleep(0.08)
    closed=[x for x in rows if x[0]+INTERVAL_MS<=end]
    times=[x[0] for x in closed]
    if len(times)<1000: raise RuntimeError("Menos de 1.000 candles fechados; dataset insuficiente.")
    if any(b<=a for a,b in zip(times,times[1:])): raise RuntimeError("Candles duplicados ou fora de ordem.")
    # Missing exchange intervals are retained as gaps; dataset construction purges
    # every feature/label window that crosses one, instead of discarding 365 days.
    # Duplicate and out-of-order timestamps remain fatal above.
    return closed

def main():
    parser=argparse.ArgumentParser(); parser.add_argument("--days",type=int,default=365); parser.add_argument("--horizon",type=int,default=12); parser.add_argument("--fee",type=float,default=0.0002); parser.add_argument("--slippage-bps",type=float,default=5.0); parser.add_argument("--out",default="artifacts/btc_ml_brain.joblib"); args=parser.parse_args()
    candles=fetch_closed_candles(args.days)
    result=train_model(candles,horizon=args.horizon,fee_per_side=args.fee,slippage_per_side=args.slippage_bps/10000,model_path=args.out)
    print(result["report"])

if __name__=="__main__": main()
