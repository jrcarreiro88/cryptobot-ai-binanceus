"""Automatic, cost-aware BTC strategy research lab; never routes orders."""
from __future__ import annotations
from typing import Any
import math
import numpy as np


def _ema(values, period):
    if len(values)<period: return None
    alpha=2.0/(period+1.0); value=float(np.mean(values[:period]))
    for item in values[period:]: value=alpha*float(item)+(1-alpha)*value
    return value


def _signal(candles, i, family, threshold, lookback):
    closes=np.asarray([float(x[4]) for x in candles[max(0,i-max(lookback+1,50)):i+1]],dtype=float)
    if np.any(closes[-lookback:]<=0): return False
    current=float(closes[-1]); prior=float(closes[-lookback-1])
    momentum=current/prior-1.0
    if family=="momentum": return momentum>threshold
    if family=="breakout":
        prior_high=max(float(x[2]) for x in candles[i-lookback:i])
        return current>prior_high
    if family=="mean_reversion":
        return momentum < -threshold and current < float(np.mean(closes[-lookback:]))
    if family=="trend_pullback":
        fast=_ema(closes[-20:],20); slow=_ema(closes[-50:],50)
        return fast is not None and slow is not None and fast>slow and current>fast and float(closes[-2])<=fast
    raise ValueError("Família de estratégia desconhecida.")


def _simulate(candles, indices, family, threshold, lookback, horizon, fee, slippage):
    trades=[]; last_exit=-1
    allowed=set(int(x) for x in indices)
    # Prefix count makes gap checks O(1), including the full indicator lookback and holding window.
    gap_prefix=[0]
    for j in range(len(candles)-1):
        gap_prefix.append(gap_prefix[-1] + int(int(candles[j+1][0])-int(candles[j][0]) != 300_000))
    for i in indices:
        i=int(i)
        exit_i=i+horizon
        if i<50 or exit_i>=len(candles) or exit_i not in allowed or i+1 not in allowed or i<=last_exit:
            continue
        # Never calculate an indicator, entry, or exit across a missing 5m interval.
        if gap_prefix[exit_i]-gap_prefix[i-49] > 0:
            continue
        if not _signal(candles,i,family,threshold,lookback): continue
        entry=float(candles[i+1][1])*(1+slippage)
        exit_price=float(candles[exit_i][4])*(1-slippage)
        if entry<=0 or exit_price<=0: continue
        net_return=(exit_price*(1-fee))/(entry*(1+fee))-1.0
        trades.append(net_return); last_exit=exit_i
    if not trades:
        return {"trades":0,"net_return":0.0,"win_rate":0.0,"profit_factor":0.0,"max_drawdown":0.0}
    equity=peak=0.0; max_dd=0.0; gains=losses=0.0
    for value in trades:
        equity+=value; peak=max(peak,equity); max_dd=max(max_dd,peak-equity)
        if value>0: gains+=value
        elif value<0: losses+=abs(value)
    return {"trades":len(trades),"net_return":float(sum(trades)),"win_rate":sum(x>0 for x in trades)/len(trades),"profit_factor":gains/losses if losses else (999.0 if gains else 0.0),"max_drawdown":max_dd}


def run_strategy_lab(candles: list[list[Any]], *, fee_per_side: float=0.0002,
                     slippage_per_side: float=0.0005, horizon: int=12,
                     min_validation_trades: int=30) -> dict[str,Any]:
    """Grid-search fixed candidate families; rank on validation, inspect test once."""
    if len(candles)<500: raise ValueError("Laboratório exige ao menos 500 candles.")
    if fee_per_side<0 or slippage_per_side<0 or horizon<1: raise ValueError("Custos/horizonte inválidos.")
    n=len(candles); a=int(n*.60); b=int(n*.80); embargo=horizon
    splits={"train":np.arange(50,max(50,a-embargo)),
            "validation":np.arange(min(n,a+embargo),max(min(n,a+embargo),b-embargo)),
            "test":np.arange(min(n,b+embargo),n-horizon)}
    if min(len(x) for x in splits.values())<50: raise ValueError("Partições temporais insuficientes.")
    candidates=[]
    for family in ("momentum","breakout","mean_reversion","trend_pullback"):
        for lookback in (12,24,48):
            for threshold in (0.002,0.004,0.006):
                metrics={name:_simulate(candles,idx,family,threshold,lookback,horizon,fee_per_side,slippage_per_side) for name,idx in splits.items() if name!="test"}
                val=metrics["validation"]
                eligible=val["trades"]>=min_validation_trades and val["net_return"]>0 and val["profit_factor"]>1.0
                candidates.append({"family":family,"lookback":lookback,"threshold":threshold,"metrics":metrics,"eligible_on_validation":eligible})
    ranked=sorted(candidates,key=lambda x:(x["eligible_on_validation"],x["metrics"]["validation"]["profit_factor"],x["metrics"]["validation"]["net_return"]),reverse=True)
    winner=next((x for x in ranked if x["eligible_on_validation"]),None)
    selected=None
    if winner is not None:
        test_metrics=_simulate(candles,splits["test"],winner["family"],winner["threshold"],winner["lookback"],horizon,fee_per_side,slippage_per_side)
        selected={**winner,"metrics":{**winner["metrics"],"test":test_metrics}}
    top=[{**x,"metrics":dict(x["metrics"])} for x in ranked[:10]]
    test_passed=False if selected is None else bool(selected["metrics"]["test"]["trades"]>=min_validation_trades and selected["metrics"]["test"]["net_return"]>0 and selected["metrics"]["test"]["profit_factor"]>1.0)
    return {"candidate_count":len(candidates),"costs":{"fee_per_side":fee_per_side,"slippage_per_side":slippage_per_side},"horizon_candles":horizon,"ranking_basis":"validation only; test is calculated once for the validation-selected candidate","selected":selected,"top_validation":top,"test_passed":test_passed,"trade_authorized":False,"warning":"Research only. No candidate is approved for live use by this lab."}


def main():
    import argparse, json
    from pathlib import Path
    from train_ml_brain import fetch_closed_candles
    parser=argparse.ArgumentParser()
    parser.add_argument("--days",type=int,default=90)
    parser.add_argument("--fee",type=float,default=0.0002)
    parser.add_argument("--slippage-bps",type=float,default=5.0)
    parser.add_argument("--horizon",type=int,default=12)
    parser.add_argument("--out",default="artifacts/strategy_lab.json")
    args=parser.parse_args()
    candles=fetch_closed_candles(args.days)
    result=run_strategy_lab(candles,fee_per_side=args.fee,slippage_per_side=args.slippage_bps/10000,horizon=args.horizon)
    path=Path(args.out); path.parent.mkdir(parents=True,exist_ok=True); path.write_text(json.dumps(result,indent=2,allow_nan=False))
    print(json.dumps(result,indent=2,allow_nan=False))

if __name__=="__main__":
    main()
