"""Independent rolling walk-forward validation; never authorizes orders."""
from __future__ import annotations
from typing import Any
import numpy as np
from strategy_lab import _simulate

FAMILIES=("momentum","breakout","mean_reversion","trend_pullback")
LOOKBACKS=(12,24,48)
THRESHOLDS=(0.002,0.004,0.006)

def run_walk_forward(candles: list[list[Any]], *, fee_per_side=0.0002,
                     slippage_per_side=0.0005, horizon=12, folds=5,
                     min_total_trades=100, min_fold_trades=10,
                     min_positive_folds=4, max_fold_drawdown=0.20):
    n=len(candles)
    if n<1000: raise ValueError("Walk-forward exige ao menos 1.000 candles.")
    if folds<3 or horizon<1 or fee_per_side<0 or slippage_per_side<0:
        raise ValueError("Parâmetros inválidos para walk-forward.")
    if not 1<=min_positive_folds<=folds: raise ValueError("min_positive_folds inválido.")
    holdout_start=int(n*0.80); start=50; end=holdout_start-horizon
    if end-start<folds*min_fold_trades*horizon:
        raise ValueError("Dados insuficientes para os folds configurados.")
    bounds=np.linspace(start,end,folds+1,dtype=int)
    fold_indices=[np.arange(int(bounds[k]),int(bounds[k+1]),dtype=int) for k in range(folds)]
    holdout_indices=np.arange(holdout_start,n-horizon,dtype=int)
    candidates=[]
    for family in FAMILIES:
        for lookback in LOOKBACKS:
            for threshold in THRESHOLDS:
                metrics=[_simulate(candles,idx,family,threshold,lookback,horizon,fee_per_side,slippage_per_side) for idx in fold_indices]
                positive=sum(m["trades"]>=min_fold_trades and m["net_return"]>0 and m["profit_factor"]>1 for m in metrics)
                trades=sum(m["trades"] for m in metrics)
                median_pf=float(np.median([m["profit_factor"] for m in metrics]))
                worst_dd=max(m["max_drawdown"] for m in metrics)
                net=sum(m["net_return"] for m in metrics)
                eligible=(trades>=min_total_trades and positive>=min_positive_folds and median_pf>1 and net>0 and worst_dd<=max_fold_drawdown)
                candidates.append({"family":family,"lookback":lookback,"threshold":threshold,"folds":metrics,
                    "positive_folds":positive,"total_trades":trades,"median_fold_profit_factor":median_pf,
                    "total_net_return":net,"worst_fold_drawdown":worst_dd,"eligible_on_walk_forward":eligible})
    ranked=sorted(candidates,key=lambda x:(x["eligible_on_walk_forward"],x["positive_folds"],x["median_fold_profit_factor"],x["total_net_return"]),reverse=True)
    winner=next((x for x in ranked if x["eligible_on_walk_forward"]),None)
    selected=None; holdout_passed=False
    if winner:
        holdout=_simulate(candles,holdout_indices,winner["family"],winner["threshold"],winner["lookback"],horizon,fee_per_side,slippage_per_side)
        holdout_passed=bool(holdout["trades"]>=min_fold_trades and holdout["net_return"]>0 and holdout["profit_factor"]>1 and holdout["max_drawdown"]<=max_fold_drawdown)
        selected={k:v for k,v in winner.items() if k!="folds"}
        selected["folds"]=winner["folds"]; selected["untouched_holdout"]=holdout
    return {"candidate_count":len(candidates),"fold_count":folds,"validation_range":[start,end],
        "holdout_start_index":holdout_start,"costs":{"fee_per_side":fee_per_side,"slippage_per_side":slippage_per_side},
        "selection_rule":"Rank validation folds only; require >=100 trades, positive net, median PF >1, >=4 positive folds, and bounded drawdown. Evaluate untouched final 20% once.",
        "selected":selected,"top_validation":[{k:v for k,v in x.items() if k!="folds"} for x in ranked[:10]],
        "walk_forward_passed":winner is not None,"holdout_passed":holdout_passed,
        "research_passed":bool(winner is not None and holdout_passed),"trade_authorized":False,
        "warning":"Research only. Historical validation is not proof of future profitability; require independent replication and live shadow forward testing."}

def main():
    import argparse,json
    from pathlib import Path
    from train_ml_brain import fetch_closed_candles
    p=argparse.ArgumentParser(); p.add_argument("--days",type=int,default=180); p.add_argument("--fee",type=float,default=.0002)
    p.add_argument("--slippage-bps",type=float,default=5.0); p.add_argument("--horizon",type=int,default=12)
    p.add_argument("--out",default="artifacts/walk_forward.json"); a=p.parse_args()
    report=run_walk_forward(fetch_closed_candles(a.days),fee_per_side=a.fee,slippage_per_side=a.slippage_bps/10000,horizon=a.horizon)
    path=Path(a.out); path.parent.mkdir(parents=True,exist_ok=True); path.write_text(json.dumps(report,indent=2,allow_nan=False))
    print(json.dumps(report,indent=2,allow_nan=False))
if __name__=="__main__": main()
