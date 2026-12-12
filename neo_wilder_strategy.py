"""Intraday BTC/USD spot strategy with transparent diagnostics.

Only completed candles are consumed. POC and order blocks are explicitly
OHLCV-derived estimates, not exchange trade-at-price/order-flow data.
"""
from __future__ import annotations
from datetime import datetime, timezone
from math import sqrt
from typing import Any

from adaptive_market_intelligence import classify_market_regime, allow_long_entry
from strategy_brain import analyze_strategy_brain
from chart_analysis_brain import analyze_chart

SWING_SIZE = 3
PROFILE_BINS = 48
MIN_REWARD_RISK = 1.5
STOP_ATR_BUFFER = 0.20
SWEEP_LOOKBACK_15M = 16
STRUCTURE_LOOKBACK_15M = 48


def _atr(candles: list[list[Any]], period: int = 14) -> float:
    if len(candles) < period + 1:
        return 0.0
    tr = []
    for i in range(1, len(candles)):
        hi, lo, prev = float(candles[i][2]), float(candles[i][3]), float(candles[i-1][4])
        tr.append(max(hi-lo, abs(hi-prev), abs(lo-prev)))
    value = sum(tr[:period]) / period
    for x in tr[period:]:
        value = ((period-1)*value+x)/period
    return value


def _sma(values: list[float], period: int) -> float | None:
    return sum(values[-period:])/period if len(values) >= period else None


def _hold(reason: str, **details: Any) -> dict[str, Any]:
    return {"signal": "HOLD", "reason": reason, **details}


def confirmed_swings(candles: list[list[Any]], left: int = SWING_SIZE,
                     right: int = SWING_SIZE) -> tuple[list[tuple[int,float]],list[tuple[int,float]]]:
    highs, lows = [], []
    for i in range(left, len(candles)-right):
        h, l = float(candles[i][2]), float(candles[i][3])
        neighbours = candles[i-left:i] + candles[i+1:i+right+1]
        if all(h > float(x[2]) for x in neighbours):
            highs.append((i,h))
        if all(l < float(x[3]) for x in neighbours):
            lows.append((i,l))
    return highs, lows


def volume_profile_poc(candles: list[list[Any]], start: int, end: int,
                       bins: int = PROFILE_BINS) -> float | None:
    """Estimate POC by assigning each candle's volume to its typical-price bin."""
    if not candles or start < 0 or end >= len(candles) or end <= start or bins < 4:
        return None
    sample = candles[start:end+1]
    lo = min(float(c[3]) for c in sample)
    hi = max(float(c[2]) for c in sample)
    if hi <= lo:
        return None
    width = (hi-lo)/bins
    hist = [0.0]*bins
    for c in sample:
        typical = (float(c[2])+float(c[3])+float(c[4]))/3
        idx = max(0,min(bins-1,int((typical-lo)/width)))
        hist[idx] += max(0.0,float(c[5]))
    if not any(hist):
        return None
    return lo+(max(range(bins),key=hist.__getitem__)+0.5)*width


def session_vwap_bands(candles_5m: list[list[Any]]) -> tuple[float,float,float] | None:
    if not candles_5m:
        return None
    ts = int(candles_5m[-1][0])
    dt = datetime.fromtimestamp(ts/1000,tz=timezone.utc)
    day_start = int(datetime(dt.year,dt.month,dt.day,tzinfo=timezone.utc).timestamp()*1000)
    session = [c for c in candles_5m if int(c[0]) >= day_start]
    weighted, total, points = 0.0,0.0,[]
    for c in session:
        p=(float(c[2])+float(c[3])+float(c[4]))/3
        v=max(0.0,float(c[5]))
        if v:
            weighted += p*v; total += v; points.append((p,v))
    if total <= 0:
        return None
    vwap=weighted/total
    variance=sum(v*(p-vwap)**2 for p,v in points)/total
    sd=sqrt(max(0.0,variance))
    return vwap,vwap+sd,vwap-sd


def _bullish_bos(candles: list[list[Any]], highs: list[tuple[int,float]],
                 lookback: int = 24) -> tuple[int,float] | None:
    for i in range(max(1,len(candles)-lookback),len(candles)):
        prev, close=float(candles[i-1][4]),float(candles[i][4])
        prior=[x for x in highs if x[0] < i]
        if prior and prev <= prior[-1][1] < close:
            return i,prior[-1][1]
    return None


def _order_block(candles: list[list[Any]], bos: tuple[int,float] | None) -> tuple[float,float] | None:
    """Mechanical demand-zone estimate: last bearish candle before recent bullish BOS."""
    if bos is None:
        return None
    for i in range(bos[0]-1,max(-1,bos[0]-13),-1):
        c=candles[i]
        if float(c[4]) < float(c[1]):
            return min(float(c[3]),float(c[1])),max(float(c[3]),float(c[1]))
    return None


def analyze(closed_5m: list[list[Any]], closed_15m: list[list[Any]],
            closed_1d: list[list[Any]], *, enforce_daily_bias: bool = False) -> dict[str,Any]:
    """Score four less-correlated intraday groups; daily SMA50 adjusts threshold.

    Daily LONG/NEUTRAL: 3/4 groups. Daily SHORT: 4/4 groups and a confirmed
    intraday reversal. SMA50 is a risk regime, never an absolute intraday veto.
    """
    ts = int(closed_5m[-1][0]) if closed_5m else 0
    trading_day = datetime.fromtimestamp(ts/1000,tz=timezone.utc).date().isoformat() if ts else ""
    diag = {
        "daily_sma50": {"status":"UNAVAILABLE","confirmed":False},
        "market_structure": {"status":"UNAVAILABLE","confirmed":False},
        "liquidity_sweep": {"status":"UNAVAILABLE","confirmed":False},
        "poc": {"status":"UNAVAILABLE","confirmed":False,"method":"OHLCV typical-price histogram estimate"},
        "vwap": {"status":"UNAVAILABLE","confirmed":False},
        "order_block": {"status":"UNAVAILABLE","confirmed":False,"method":"last bearish candle before BOS estimate"},
        "bullish_reversal_5m": {"status":"UNAVAILABLE","confirmed":False},
        "adaptive_market_regime": {"status":"UNAVAILABLE","confirmed":False},
    }
    base={"trading_date":trading_day,"diagnostics":diag,"confluences":{},
          "poc_method":"OHLCV typical-price histogram estimate; not trade-at-price data",
          "order_block_method":"Candle-based demand-zone estimate; not institutional order flow"}
    if len(closed_5m)<30 or len(closed_15m)<40 or len(closed_1d)<51:
        return _hold("Aguardando histórico suficiente de 5m, 15m e diário.",**base)

    # Attach the richer chart report for observability only; it does not alter
    # confluence thresholds, risk checks, or order authorization.
    if min(len(closed_5m),len(closed_15m),len(closed_1d)) >= 60:
        try:
            base["chart_analysis"] = analyze_chart({"5m":closed_5m,"15m":closed_15m,"1d":closed_1d})
        except ValueError as exc:
            base["chart_analysis"] = {"decision":"HOLD","trade_authorized":False,"reason":str(exc)}
    else:
        base["chart_analysis"] = {"decision":"HOLD","trade_authorized":False,
                                  "reason":"Histórico insuficiente para análise gráfica completa."}

    # The strategy brain evaluates candle patterns and trend/momentum across 5m/15m/1d.
    brain = analyze_strategy_brain(closed_5m, closed_15m, closed_1d)
    diag["strategy_brain"] = {"status": brain.get("decision", "HOLD"), "confirmed": brain.get("decision") == "BUY"}
    base["strategy_brain"] = brain

    daily_closes=[float(c[4]) for c in closed_1d]
    sma50=_sma(daily_closes,50)
    daily_atr=_atr(closed_1d[-100:],14)
    if sma50 is None or daily_atr<=0:
        return _hold("SMA50/ATR diário indisponível.",**base)
    daily_close=daily_closes[-1]
    bias="LONG" if daily_close>sma50 else ("SHORT" if daily_close<sma50 else "NEUTRAL")
    diag["daily_sma50"]={"status":bias,"confirmed":bias=="LONG","close":daily_close,"sma50":sma50,
                         "role":"risk_regime_not_absolute_veto"}
    if enforce_daily_bias and bias!="LONG":
        return _hold("Filtro diário legado solicitado; viés não comprador.",daily_bias=bias,daily_sma50=sma50,**base)

    # Adaptive regime intelligence is a conservative gate, not a standalone predictor.
    regime = classify_market_regime(closed_5m)
    diag["adaptive_market_regime"] = {
        "status": regime.get("regime", "UNAVAILABLE"),
        "confirmed": regime.get("regime") == "UPTREND",
        **regime,
    }
    if regime.get("regime") == "UNAVAILABLE":
        return _hold(regime.get("reason", "Regime indisponível."), daily_bias=bias,
                     daily_sma50=sma50, market_regime=regime, **base)
    if regime.get("regime") in ("VOLATILE", "RANGE", "DOWNTREND"):
        return _hold(regime.get("reason", "Regime não permite compra."), daily_bias=bias,
                     daily_sma50=sma50, market_regime=regime, **base)

    highs,lows=confirmed_swings(closed_15m)
    if len(highs)<2 or len(lows)<2:
        return _hold("Pivôs 15m insuficientes para estrutura.",daily_bias=bias,daily_sma50=sma50,**base)
    hh=highs[-1][1]>highs[-2][1]
    hl=lows[-1][1]>lows[-2][1]
    bos=_bullish_bos(closed_15m,highs)
    structure=(hh and hl) or bos is not None
    diag["market_structure"]={"status":"CONFIRMED" if structure else "NOT_CONFIRMED",
                              "confirmed":structure,"higher_high":hh,"higher_low":hl,"bos":bos is not None}

    # Scan all recent confirmed lows, not just the newest pivot, across 16 completed 15m bars.
    sweep=False; sweep_level=None
    scan_from=max(0,len(closed_15m)-SWEEP_LOOKBACK_15M)
    recent_lows=[(i,p) for i,p in lows if i < scan_from+SWEEP_LOOKBACK_15M-3]
    for i in range(scan_from,len(closed_15m)):
        prior=[(pi,p) for pi,p in recent_lows if pi < i and i-pi <= 48]
        for _,level in reversed(prior):
            if float(closed_15m[i][3]) < level and float(closed_15m[i][4]) > level:
                sweep=True;sweep_level=level;break
        if sweep: break
    diag["liquidity_sweep"]={"status":"CONFIRMED" if sweep else "NOT_CONFIRMED",
                              "confirmed":sweep,"level":sweep_level,"lookback_15m":SWEEP_LOOKBACK_15M}

    # Anchor the profile to the latest confirmed low before the most recent confirmed high.
    latest_hi_i=highs[-1][0]
    prior_lows=[x for x in lows if x[0]<latest_hi_i]
    profile_start=prior_lows[-1][0] if prior_lows else max(0,len(closed_15m)-48)
    poc=volume_profile_poc(closed_15m,profile_start,len(closed_15m)-1)
    atr5=_atr(closed_5m[-100:],14)
    last,prev=closed_5m[-1],closed_5m[-2]
    close=float(last[4])
    tolerance=max(atr5*0.20,close*0.00015) if atr5>0 else close*0.00015
    poc_reclaim=bool(poc is not None and close>poc and min(float(c[3]) for c in closed_5m[-5:])<=poc+tolerance)
    diag["poc"]={"status":"CONFIRMED" if poc_reclaim else ("NOT_CONFIRMED" if poc is not None else "UNAVAILABLE"),
                 "confirmed":poc_reclaim,"value":poc,"method":"OHLCV typical-price histogram estimate"}
    vdata=session_vwap_bands(closed_5m)
    if vdata:
        vwap,upper,lower=vdata
        vwap_reclaim=close>vwap and (float(last[3])<=vwap+tolerance or float(prev[4])<=vwap)
        diag["vwap"]={"status":"CONFIRMED" if vwap_reclaim else "NOT_CONFIRMED",
                      "confirmed":vwap_reclaim,"value":vwap,"upper":upper,"lower":lower}
    else:
        vwap_reclaim=False;vwap=upper=lower=None

    ob=_order_block(closed_15m,bos)
    ob_retest=False
    if ob:
        ob_retest=(float(last[3])<=ob[1]+tolerance and float(last[2])>=ob[0] and close>ob[1])
    diag["order_block"]={"status":"CONFIRMED" if ob_retest else ("NOT_CONFIRMED" if ob else "UNAVAILABLE"),
                         "confirmed":ob_retest,"zone":ob,"method":"last bearish candle before BOS estimate"}

    reversal=(float(last[4])>float(last[1]) and float(last[4])>float(prev[2])
              and float(last[1])<=max(float(prev[1]),float(prev[4])))
    diag["bullish_reversal_5m"]={"status":"CONFIRMED" if reversal else "NOT_CONFIRMED","confirmed":reversal}

    # Count value-area reclaim once, so POC and VWAP (correlated price-location signals)
    # cannot inflate the score independently.
    value_reclaim=poc_reclaim or vwap_reclaim
    groups={"market_structure":structure,"liquidity_sweep":sweep,
            "value_area_reclaim":value_reclaim,"order_block_retest":ob_retest}
    score=sum(groups.values())
    required=4 if bias=="SHORT" else 3
    base.update({"daily_bias":bias,"daily_sma50":sma50,"daily_atr14":daily_atr,
                 "poc":poc,"vwap":vwap,"vwap_upper":upper,"vwap_lower":lower,
                 "liquidity_sweep":sweep,"order_block":ob,"bullish_structure":structure,
                 "confluences":groups,"confluence_score":score,"required_confluences":required,
                 "bullish_reversal":reversal})
    if score<required:
        return _hold(f"Confluência intradiária insuficiente: {score}/{required} grupos independentes.",**base)
    if not (poc_reclaim or vwap_reclaim):
        return _hold("Aguardando retomada do POC estimado ou VWAP.",**base)
    if not reversal:
        return _hold("Aguardando candle comprador confirmado de 5m.",**base)
    if atr5<=0:
        return _hold("ATR de 5m indisponível.",**base)

    recent_low=min(float(c[3]) for c in closed_5m[-8:])
    structure_low=min(lows[-1][1],recent_low)
    if ob: structure_low=min(structure_low,ob[0])
    stop=structure_low-STOP_ATR_BUFFER*atr5
    risk=close-stop
    if risk<=0:
        return _hold("Stop estrutural inválido.",**base)
    overhead=sorted(p for _,p in highs if p>close)
    target=overhead[0] if overhead else close+2*risk
    reward=target-close
    rr=reward/risk if risk>0 else 0
    base.update({"stop_price":stop,"target_price":target,"risk_distance":risk,
                 "reward_distance":reward,"reward_risk":rr,"entry_price":close,
                 "atr14":atr5,"fair_price":poc or vwap,"session_id":trading_day})
    if reward<=0 or rr<MIN_REWARD_RISK:
        return _hold("Risco/retorno projetado abaixo de 1:1.5.",**base)
    regime_allowed, regime_reason = allow_long_entry(regime, bias, score, required)
    if not regime_allowed:
        return _hold(regime_reason, market_regime=regime, **base)
    if brain.get("decision") != "BUY":
        return _hold("Cérebro de estratégias não confirmou compra: " + brain.get("reason", "sem confirmação."), **base)
    setup="SWEEP_VALUE_RECLAIM" if sweep and value_reclaim else ("BOS_PULLBACK" if bos else "INTRADAY_CONTINUATION")
    return {"signal":"BUY","reason":f"Setup intradiário: {score}/4 grupos; viés diário {bias}; reversão 5m confirmada.",
            "setup_type":setup,"daily_bias":bias,"daily_sma50":sma50,"daily_atr14":daily_atr,
            "poc":poc,"vwap":vwap,"vwap_upper":upper,"vwap_lower":lower,
            "liquidity_sweep":sweep,"order_block":ob,"bullish_structure":structure,
            "confluence_score":score,"required_confluences":required,"confluences":groups,
            "diagnostics":diag,"market_regime":regime,"strategy_brain":brain,"poc_method":base["poc_method"],"order_block_method":base["order_block_method"],
            "entry_price":close,"stop_price":stop,"target_price":target,"risk_distance":risk,
            "reward_distance":reward,"reward_risk":rr,"atr14":atr5,"fair_price":poc or vwap,
            "trading_date":trading_day,"session_id":trading_day}
