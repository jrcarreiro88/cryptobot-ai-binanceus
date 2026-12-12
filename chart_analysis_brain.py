"""Comprehensive, explainable OHLCV chart-analysis brain.

Consumes completed candles only. All price levels derived from OHLCV are
estimates; this module does not infer order-book liquidity or authorize trades.
"""
from __future__ import annotations
from math import isfinite
from typing import Any

VERSION = "1.0.0"


def _validate(candles: list[list[Any]], minimum: int = 60) -> list[list[float]]:
    if len(candles) < minimum:
        raise ValueError(f"São necessários ao menos {minimum} candles fechados.")
    out = []
    last_ts = None
    for row in candles:
        if len(row) < 6:
            raise ValueError("Cada candle precisa conter timestamp, OHLC e volume.")
        ts, o, h, l, c, v = int(row[0]), *[float(x) for x in row[1:6]]
        if not all(isfinite(x) for x in (o,h,l,c,v)) or min(o,h,l,c) <= 0 or v < 0:
            raise ValueError("OHLCV inválido; análise bloqueada.")
        if h < max(o,c,l) or l > min(o,c,h):
            raise ValueError("Relação OHLC inconsistente; análise bloqueada.")
        if last_ts is not None and ts <= last_ts:
            raise ValueError("Candles duplicados ou fora de ordem.")
        last_ts = ts
        out.append([float(ts),o,h,l,c,v])
    return out


def _ema(values: list[float], period: int) -> float | None:
    if len(values) < period: return None
    value=sum(values[:period])/period; alpha=2/(period+1)
    for x in values[period:]: value=alpha*x+(1-alpha)*value
    return value


def _rsi(values: list[float], period: int=14) -> float | None:
    if len(values) <= period: return None
    changes=[values[i]-values[i-1] for i in range(1,len(values))]
    gains=sum(max(x,0) for x in changes[-period:])/period
    losses=sum(max(-x,0) for x in changes[-period:])/period
    if losses == 0: return 100.0 if gains else 50.0
    rs=gains/losses
    return 100-100/(1+rs)


def _atr(c: list[list[float]], period: int=14) -> float | None:
    if len(c) < period+1: return None
    tr=[max(c[i][2]-c[i][3],abs(c[i][2]-c[i-1][4]),abs(c[i][3]-c[i-1][4])) for i in range(1,len(c))]
    value=sum(tr[:period])/period
    for x in tr[period:]: value=((period-1)*value+x)/period
    return value


def _ema_series(values: list[float], period: int) -> list[float | None]:
    if len(values)<period: return [None]*len(values)
    out: list[float | None]=[None]*(period-1)
    value=sum(values[:period])/period
    out.append(value); alpha=2/(period+1)
    for item in values[period:]:
        value=alpha*item+(1-alpha)*value
        out.append(value)
    return out


def _macd(closes: list[float]) -> dict[str,float] | None:
    if len(closes)<35: return None
    fast=_ema_series(closes,12); slow=_ema_series(closes,26)
    line=[a-b for a,b in zip(fast,slow) if a is not None and b is not None]
    signal=_ema(line,9)
    if signal is None: return None
    return {"line":line[-1],"signal":signal,"histogram":line[-1]-signal}


def _adx(c: list[list[float]], period: int=14) -> float | None:
    if len(c)<period*2+1: return None
    plus=[]; minus=[]; tr=[]
    for i in range(1,len(c)):
        up=c[i][2]-c[i-1][2]; down=c[i-1][3]-c[i][3]
        plus.append(up if up>down and up>0 else 0.0)
        minus.append(down if down>up and down>0 else 0.0)
        tr.append(max(c[i][2]-c[i][3],abs(c[i][2]-c[i-1][4]),abs(c[i][3]-c[i-1][4])))
    dx=[]
    for i in range(period-1,len(tr)):
        atr=sum(tr[i-period+1:i+1])/period
        if atr<=0: continue
        p=100*(sum(plus[i-period+1:i+1])/period)/atr
        m=100*(sum(minus[i-period+1:i+1])/period)/atr
        dx.append(100*abs(p-m)/max(p+m,1e-12))
    if len(dx)<period: return None
    return sum(dx[-period:])/period


def _pivots(c: list[list[float]], left: int=3, right: int=3):
    highs=[]; lows=[]
    for i in range(left,len(c)-right):
        if all(c[i][2]>c[j][2] for j in list(range(i-left,i))+list(range(i+1,i+right+1))): highs.append((i,c[i][2]))
        if all(c[i][3]<c[j][3] for j in list(range(i-left,i))+list(range(i+1,i+right+1))): lows.append((i,c[i][3]))
    return highs,lows


def _levels(points: list[tuple[int,float]], price: float, tolerance: float) -> list[float]:
    groups=[]
    for _,level in points:
        match=next((g for g in groups if abs(level-sum(g)/len(g))<=tolerance),None)
        if match is None: groups.append([level])
        else: match.append(level)
    return sorted((sum(g)/len(g) for g in groups),key=lambda x:abs(x-price))


def _patterns(c: list[list[float]]) -> dict[str,str]:
    a,b,x=c[-3:]; o,h,l,cl=x[1:5]; po,ph,pl,pc=b[1:5]
    body=abs(cl-o); span=max(h-l,1e-12); upper=h-max(o,cl); lower=min(o,cl)-l
    found={}
    if pc<po and cl>o and o<=pc and cl>=po: found["bullish_engulfing"]="bullish"
    if pc>po and cl<o and o>=pc and cl<=po: found["bearish_engulfing"]="bearish"
    if body/span<=.35 and lower>=2*body and upper<=max(body,.12*span): found["hammer"]="bullish"
    if body/span<=.35 and upper>=2*body and lower<=max(body,.12*span): found["shooting_star"]="bearish"
    if body/span<=.08: found["doji"]="neutral"
    if h<ph and l>pl: found["inside_bar"]="neutral"
    if a[4]<a[1] and abs(pc-po)<=abs(a[4]-a[1])*.45 and cl>o and cl>(a[1]+a[4])/2: found["morning_star"]="bullish"
    if a[4]>a[1] and abs(pc-po)<=abs(a[4]-a[1])*.45 and cl<o and cl<(a[1]+a[4])/2: found["evening_star"]="bearish"
    if cl>o and body/span>=.85: found["bullish_marubozu"]="bullish"
    if cl<o and body/span>=.85: found["bearish_marubozu"]="bearish"
    return found


def _frame(candles: list[list[Any]]) -> dict[str,Any]:
    c=_validate(candles); closes=[x[4] for x in c]; volumes=[x[5] for x in c]
    price=closes[-1]; e20=_ema(closes,20); e50=_ema(closes,50); e200=_ema(closes,200)
    rsi=_rsi(closes); atr=_atr(c); macd=_macd(closes); adx=_adx(c)
    mean=sum(closes[-20:])/20; sd=(sum((x-mean)**2 for x in closes[-20:])/20)**.5
    avgvol=sum(volumes[-21:-1])/20; vr=volumes[-1]/avgvol if avgvol>0 else None
    highs,lows=_pivots(c); tol=max((atr or price*.002)*.35,price*.0005)
    supports=[x for x in _levels(lows,price,tol) if x<price]
    resistances=[x for x in _levels(highs,price,tol) if x>price]
    trend="MIXED"
    if e20 and e50 and price>e20>e50: trend="BULLISH"
    elif e20 and e50 and price<e20<e50: trend="BEARISH"
    structure="UNAVAILABLE"
    if len(highs)>=2 and len(lows)>=2:
        hh=highs[-1][1]>highs[-2][1]; hl=lows[-1][1]>lows[-2][1]
        lh=highs[-1][1]<highs[-2][1]; ll=lows[-1][1]<lows[-2][1]
        structure="UPTREND" if hh and hl else ("DOWNTREND" if lh and ll else "RANGE_OR_TRANSITION")
    # UTC-day VWAP from the available candles belonging to the latest UTC date.
    day=c[-1][0]//86400000
    session=[x for x in c if x[0]//86400000==day]
    total=sum(x[5] for x in session)
    vwap=sum(((x[2]+x[3]+x[4])/3)*x[5] for x in session)/total if total and len(session)>=2 else None
    patterns=_patterns(c)
    fib={}
    if highs and lows:
        last_high=highs[-1]; last_low=lows[-1]
        if last_high[0] > last_low[0]:
            prior_lows=[x for x in lows if x[0] < last_high[0]]
            if prior_lows:
                swing_low=prior_lows[-1][1]; swing_high=last_high[1]
                if swing_high>swing_low:
                    fib={"direction":"UP","levels":{str(k):swing_high-(swing_high-swing_low)*k for k in (.236,.382,.5,.618,.786)}}
        else:
            prior_highs=[x for x in highs if x[0] < last_low[0]]
            if prior_highs:
                swing_high=prior_highs[-1][1]; swing_low=last_low[1]
                if swing_high>swing_low:
                    fib={"direction":"DOWN","levels":{str(k):swing_low+(swing_high-swing_low)*k for k in (.236,.382,.5,.618,.786)}}
    return {"candles":len(c),"close":price,"trend":trend,"market_structure":structure,
            "ema":{"20":e20,"50":e50,"200":e200},"rsi14":rsi,"macd":macd,
            "bollinger20":{"middle":mean,"upper":mean+2*sd,"lower":mean-2*sd},
            "atr14":atr,"atr_percent":atr/price if atr else None,"adx14":adx,
            "volume_ratio20":vr,"vwap_utc_session":vwap,"support_levels":supports[:5],
            "resistance_levels":resistances[:5],"fibonacci_retracements":fib,
            "confirmed_swing_highs":len(highs),"confirmed_swing_lows":len(lows),
            "patterns":patterns,"latest_candle_timestamp":int(c[-1][0])}


def analyze_chart(candles_by_timeframe: dict[str,list[list[Any]]]) -> dict[str,Any]:
    """Analyze supplied completed timeframes and return explainable, non-executable view."""
    if not isinstance(candles_by_timeframe,dict) or not candles_by_timeframe:
        raise ValueError("Informe ao menos um timeframe com candles fechados.")
    frames={name:_frame(rows) for name,rows in candles_by_timeframe.items()}
    bullish=sum(x["trend"]=="BULLISH" for x in frames.values())
    bearish=sum(x["trend"]=="BEARISH" for x in frames.values())
    # Use 5m as the tactical trigger timeframe when available; otherwise preserve input order.
    latest=frames["5m"] if "5m" in frames else next(reversed(frames.values()))
    patterns=latest["patterns"]
    bull_patterns=[k for k,v in patterns.items() if v=="bullish"]
    bear_patterns=[k for k,v in patterns.items() if v=="bearish"]
    rsi=latest["rsi14"]; adx=latest["adx14"]
    momentum="BULLISH" if latest["macd"] and latest["macd"]["histogram"]>0 else ("BEARISH" if latest["macd"] else "UNAVAILABLE")
    score=0
    score += 2 if bullish>bearish else (-2 if bearish>bullish else 0)
    score += 1 if momentum=="BULLISH" else (-1 if momentum=="BEARISH" else 0)
    score += 1 if bull_patterns else (-1 if bear_patterns else 0)
    score += 1 if rsi is not None and 50<=rsi<=68 else (-1 if rsi is not None and rsi<40 else 0)
    decision="BUY_CANDIDATE" if score>=3 else ("SELL_PRESSURE" if score<=-3 else "HOLD")
    return {"version":VERSION,"decision":decision,"score":score,
            "score_is_probability":False,"trade_authorized":False,
            "timeframe_alignment":{"bullish":bullish,"bearish":bearish,"total":len(frames)},
            "momentum":momentum,"bullish_patterns":bull_patterns,"bearish_patterns":bear_patterns,
            "adx_trend_strength":adx,"timeframes":frames,
            "warning":"Indicadores e níveis são evidências técnicas, não previsão garantida. VWAP, perfil e níveis são estimativas OHLCV; confirmar com dados de execução e custos."}
