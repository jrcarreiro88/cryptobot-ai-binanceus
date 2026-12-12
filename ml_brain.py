"""Leakage-aware supervised ML research brain for BTC/USD OHLCV."""
from __future__ import annotations
from pathlib import Path
from typing import Any
import json
import joblib
import numpy as np
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import accuracy_score, precision_score, recall_score, roc_auc_score
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

FEATURE_NAMES=("ret_1","ret_3","ret_6","ret_12","ema12_gap","ema26_gap","volatility_12","volatility_36","atr_pct_14","range_pct","body_pct","upper_wick_pct","lower_wick_pct","volume_ratio_20","rsi_14","efficiency_20")
MODEL_VERSION="0.1.0"

def _ema(values, period):
    alpha=2.0/(period+1.0); out=float(np.mean(values[:period]))
    for value in values[period:]: out=alpha*float(value)+(1-alpha)*out
    return out

def _features(candles, i):
    rows=candles[max(0,i-35):i+1]
    closes=np.asarray([float(x[4]) for x in rows]); highs=np.asarray([float(x[2]) for x in rows]); lows=np.asarray([float(x[3]) for x in rows]); opens=np.asarray([float(x[1]) for x in rows]); volumes=np.asarray([float(x[5]) for x in rows])
    c=float(closes[-1])
    if c<=0 or np.any(closes[-36:]<=0): raise ValueError("Preço inválido nas features.")
    returns=closes[1:]/closes[:-1]-1.0
    delta=np.diff(closes[-15:]); gains=float(np.maximum(delta,0).mean()); losses=float(np.maximum(-delta,0).mean())
    rsi=100.0 if losses==0 and gains>0 else (50.0 if losses==0 else 100.0-100.0/(1.0+gains/losses))
    tr=[]
    for j in range(max(1,len(rows)-14),len(rows)): tr.append(max(highs[j]-lows[j],abs(highs[j]-closes[j-1]),abs(lows[j]-closes[j-1])))
    atr_pct=float(np.mean(tr))/c
    path=float(np.abs(np.diff(closes[-21:])).sum()); efficiency=abs(float(closes[-1]-closes[-21]))/path if path else 0.0
    avg_volume=float(volumes[-21:-1].mean()); volume_ratio=float(volumes[-1]/avg_volume) if avg_volume>0 else 0.0
    span=max(float(highs[-1]-lows[-1]),1e-12); body=abs(c-float(opens[-1]))
    return [float(closes[-1]/closes[-2]-1),float(closes[-1]/closes[-4]-1),float(closes[-1]/closes[-7]-1),float(closes[-1]/closes[-13]-1),c/_ema(closes[-12:],12)-1,c/_ema(closes[-26:],26)-1,float(np.std(returns[-12:])),float(np.std(returns[-36:])),atr_pct,span/c,body/span,(float(highs[-1])-max(float(opens[-1]),c))/span,(min(float(opens[-1]),c)-float(lows[-1]))/span,volume_ratio,rsi,efficiency]

def build_dataset(candles, horizon=12, fee_per_side=0.0002, slippage_per_side=0.0005, edge_buffer=0.0005):
    """Feature row at i; label uses only the close at i+horizon."""
    if horizon<1 or len(candles)<80+horizon: raise ValueError("Histórico insuficiente para treinamento.")
    if min(fee_per_side,slippage_per_side,edge_buffer)<0: raise ValueError("Custos não podem ser negativos.")
    x=[]; y=[]; timestamps=[]
    for i in range(36,len(candles)-horizon):
        # Exclude any sample whose feature/label horizon crosses a missing 5m candle.
        if any(int(candles[j+1][0])-int(candles[j][0]) != 300_000 for j in range(i-35,i+horizon)):
            continue
        entry=float(candles[i+1][1]); future=float(candles[i+horizon][4])
        if entry<=0 or future<=0: continue
        net_return=(future*(1-fee_per_side)*(1-slippage_per_side))/(entry*(1+fee_per_side)*(1+slippage_per_side))-1.0
        x.append(_features(candles,i)); y.append(int(net_return>edge_buffer)); timestamps.append(int(candles[i][0]))
    if not x: raise ValueError("Nenhuma amostra válida foi criada.")
    return np.asarray(x,dtype=float),np.asarray(y,dtype=int),np.asarray(timestamps,dtype=np.int64)

def chronological_split(n,train_fraction=0.60,validation_fraction=0.20,embargo=12):
    if n<100 or not 0<train_fraction<1 or not 0<validation_fraction<1 or train_fraction+validation_fraction>=1: raise ValueError("Tamanho ou frações inválidas para split temporal.")
    a=int(n*train_fraction); b=int(n*(train_fraction+validation_fraction))
    train=np.arange(0,max(0,a-embargo)); validation=np.arange(min(n,a+embargo),max(min(n,a+embargo),b-embargo)); test=np.arange(min(n,b+embargo),n)
    if min(len(train),len(validation),len(test))<20: raise ValueError("Cada partição precisa ter ao menos 20 amostras após purge.")
    return {"train":train,"validation":validation,"test":test}

def _metrics(model,x,y):
    probs=model.predict_proba(x)[:,1]; preds=(probs>=0.5).astype(int)
    return {"samples":int(len(y)),"positive_rate":float(y.mean()),"accuracy":float(accuracy_score(y,preds)),"precision":float(precision_score(y,preds,zero_division=0)),"recall":float(recall_score(y,preds,zero_division=0)),"roc_auc":float(roc_auc_score(y,probs)) if len(np.unique(y))==2 else None}

def train_model(candles,*,horizon=12,fee_per_side=0.0002,slippage_per_side=0.0005,model_path=None):
    x,y,timestamps=build_dataset(candles,horizon,fee_per_side,slippage_per_side); split=chronological_split(len(y),embargo=horizon)
    if len(np.unique(y[split["train"]]))<2: raise ValueError("Treino contém apenas uma classe; não é possível treinar.")
    model=Pipeline([("scale",StandardScaler()),("classifier",LogisticRegression(max_iter=2000,class_weight="balanced",random_state=42))])
    model.fit(x[split["train"]],y[split["train"]])
    report={"model":"LogisticRegression","model_version":MODEL_VERSION,"feature_names":list(FEATURE_NAMES),"horizon_candles":horizon,"fee_per_side":fee_per_side,"slippage_per_side":slippage_per_side,"train":_metrics(model,x[split["train"]],y[split["train"]]),"validation":_metrics(model,x[split["validation"]],y[split["validation"]]),"test":_metrics(model,x[split["test"]],y[split["test"]]),"split_timestamps":{"train_end":int(timestamps[split["train"][-1]]),"validation_start":int(timestamps[split["validation"][0]]),"validation_end":int(timestamps[split["validation"][-1]]),"test_start":int(timestamps[split["test"][0]]),"test_end":int(timestamps[split["test"][-1]])},"trade_authorized":False,"warning":"Métricas classificatórias não provam rentabilidade; exige backtest executável e forward test."}
    if model_path is not None:
        path=Path(model_path); path.parent.mkdir(parents=True,exist_ok=True); joblib.dump({"model":model,"report":report},path); path.with_suffix(".json").write_text(json.dumps(report,indent=2))
    return {"model":model,"report":report}

def predict_candidate(model,candles,threshold=0.60):
    if not 0.5<threshold<1: raise ValueError("Threshold precisa ser maior que 0.5 e menor que 1.")
    if len(candles)<36: return {"decision":"HOLD","probability":None,"trade_authorized":False,"reason":"Histórico insuficiente."}
    x=np.asarray([_features(candles,len(candles)-1)],dtype=float); probability=float(model.predict_proba(x)[0,1])
    return {"decision":"BUY_CANDIDATE" if probability>=threshold else "HOLD","probability":probability,"threshold":threshold,"trade_authorized":False}

def load_model(path):
    artifact=joblib.load(path)
    if not isinstance(artifact,dict) or "model" not in artifact or "report" not in artifact: raise ValueError("Artefato de modelo inválido.")
    return artifact
