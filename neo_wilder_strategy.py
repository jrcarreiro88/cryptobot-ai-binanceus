"""Rules-based BTC/USD spot adaptation of the Neo Wilder concepts.

Uses only completed candles. Volume Profile is an OHLCV candle-distribution
approximation (not exchange trade-at-price data); VWAP is UTC-day anchored.
No short entries are emitted because the execution account is spot-only.
"""
from __future__ import annotations

from datetime import datetime, timezone
from math import sqrt
from typing import Any

SWING_SIZE = 3
PROFILE_BINS = 48
MIN_REWARD_RISK = 1.5
STOP_ATR_BUFFER = 0.20
MIN_CONFLUENCE_SCORE = 4


def _atr(candles: list[list[Any]], period: int = 14) -> float:
    if len(candles) < period + 1:
        return 0.0
    true_ranges = []
    for i in range(1, len(candles)):
        high, low = float(candles[i][2]), float(candles[i][3])
        previous_close = float(candles[i - 1][4])
        true_ranges.append(max(high - low, abs(high - previous_close), abs(low - previous_close)))
    value = sum(true_ranges[:period]) / period
    for current in true_ranges[period:]:
        value = ((period - 1) * value + current) / period
    return value


def _sma(values: list[float], period: int) -> float | None:
    if len(values) < period:
        return None
    return sum(values[-period:]) / period


def _hold(reason: str, **details: Any) -> dict[str, Any]:
    return {"signal": "HOLD", "reason": reason, **details}


def confirmed_swings(
    candles: list[list[Any]], left: int = SWING_SIZE, right: int = SWING_SIZE
) -> tuple[list[tuple[int, float]], list[tuple[int, float]]]:
    """Return confirmed, non-repainting pivot highs/lows (index, price)."""
    highs: list[tuple[int, float]] = []
    lows: list[tuple[int, float]] = []
    for i in range(left, len(candles) - right):
        high = float(candles[i][2])
        low = float(candles[i][3])
        neighbours = candles[i - left:i] + candles[i + 1:i + right + 1]
        if neighbours and all(high > float(row[2]) for row in neighbours):
            highs.append((i, high))
        if neighbours and all(low < float(row[3]) for row in neighbours):
            lows.append((i, low))
    return highs, lows


def volume_profile_poc(
    candles: list[list[Any]], start: int, end: int, bins: int = PROFILE_BINS
) -> float | None:
    """Estimate POC by spreading each candle's reported volume over its range."""
    if not candles or start < 0 or end >= len(candles) or end <= start or bins < 4:
        return None
    sample = candles[start:end + 1]
    low = min(float(candle[3]) for candle in sample)
    high = max(float(candle[2]) for candle in sample)
    if high <= low:
        return None
    bin_width = (high - low) / bins
    histogram = [0.0] * bins
    for candle in sample:
        candle_low, candle_high = float(candle[3]), float(candle[2])
        volume = max(0.0, float(candle[5]))
        first = max(0, min(bins - 1, int((candle_low - low) / bin_width)))
        last = max(0, min(bins - 1, int((candle_high - low) / bin_width)))
        count = last - first + 1
        share = volume / count if count else 0.0
        for idx in range(first, last + 1):
            histogram[idx] += share
    poc_index = max(range(bins), key=histogram.__getitem__)
    return low + (poc_index + 0.5) * bin_width


def session_vwap_bands(
    candles_5m: list[list[Any]],
) -> tuple[float, float, float] | None:
    """UTC-day VWAP and volume-weighted one-standard-deviation bands."""
    if not candles_5m:
        return None
    last_timestamp = int(candles_5m[-1][0])
    now = datetime.fromtimestamp(last_timestamp / 1000, tz=timezone.utc)
    start = int(datetime(now.year, now.month, now.day, tzinfo=timezone.utc).timestamp() * 1000)
    session = [candle for candle in candles_5m if int(candle[0]) >= start]
    if not session:
        return None

    weighted_price = 0.0
    total_volume = 0.0
    price_volume: list[tuple[float, float]] = []
    for candle in session:
        typical_price = (float(candle[2]) + float(candle[3]) + float(candle[4])) / 3.0
        volume = max(0.0, float(candle[5]))
        if volume:
            weighted_price += typical_price * volume
            total_volume += volume
            price_volume.append((typical_price, volume))
    if total_volume <= 0:
        return None

    vwap = weighted_price / total_volume
    variance = sum(volume * (price - vwap) ** 2 for price, volume in price_volume) / total_volume
    deviation = sqrt(max(0.0, variance))
    return vwap, vwap + deviation, vwap - deviation


def _bullish_bos(
    candles: list[list[Any]], swing_highs: list[tuple[int, float]], lookback: int = 24
) -> tuple[int, float] | None:
    """Find a completed close-through of a prior confirmed swing high."""
    first = max(1, len(candles) - lookback)
    found = None
    for index in range(first, len(candles)):
        previous_close = float(candles[index - 1][4])
        close = float(candles[index][4])
        levels = [(pivot_index, price) for pivot_index, price in swing_highs if pivot_index < index]
        if levels:
            _, level = levels[-1]
            if previous_close <= level < close:
                found = (index, level)
    return found


def _order_block(
    candles: list[list[Any]], bos: tuple[int, float] | None
) -> tuple[float, float] | None:
    """Approximate bullish OB: last bearish 15m candle before a recent bullish BOS."""
    if bos is None:
        return None
    bos_index = bos[0]
    for index in range(bos_index - 1, max(-1, bos_index - 13), -1):
        candle = candles[index]
        if float(candle[4]) < float(candle[1]):
            return min(float(candle[3]), float(candle[1])), max(float(candle[3]), float(candle[1]))
    return None


def analyze(
    closed_5m: list[list[Any]],
    closed_15m: list[list[Any]],
    closed_1d: list[list[Any]],
    *,
    enforce_daily_bias: bool = True,
) -> dict[str, Any]:
    """Produce a long-only setup from multi-timeframe Neo Wilder confluence.

    Daily SMA50 bias, 15m confirmed HH/HL or BOS, liquidity sweep, estimated
    POC retest, UTC VWAP retest, approximate demand/OB retest, and a completed
    5m bullish reversal are combined. At least four of six confluences and
    1.5R projected reward are required before a BUY is emitted.
    """
    if len(closed_5m) < 30 or len(closed_15m) < 40 or len(closed_1d) < 51:
        return _hold("Aguardando histórico suficiente de 5m, 15m e diário.")

    last_5m, previous_5m = closed_5m[-1], closed_5m[-2]
    last_timestamp = int(last_5m[0])
    trading_day = datetime.fromtimestamp(last_timestamp / 1000, tz=timezone.utc).date().isoformat()

    daily_closes = [float(candle[4]) for candle in closed_1d]
    daily_sma50 = _sma(daily_closes, 50)
    daily_atr14 = _atr(closed_1d[-100:], 14)
    if daily_sma50 is None or daily_atr14 <= 0:
        return _hold("SMA50/ATR14 diário indisponível.", trading_date=trading_day)

    daily_close = daily_closes[-1]
    daily_bias = "LONG" if daily_close > daily_sma50 else (
        "SHORT" if daily_close < daily_sma50 else "NEUTRAL"
    )
    if daily_bias != "LONG" and enforce_daily_bias:
        return _hold(
            "Viés diário não comprador; BTC/USD spot não abre posições vendidas.",
            trading_date=trading_day, daily_bias=daily_bias, daily_sma50=daily_sma50,
            daily_bias_blocked=True,
        )

    swing_highs, swing_lows = confirmed_swings(closed_15m)
    if len(swing_highs) < 2 or len(swing_lows) < 2:
        return _hold(
            "Ainda não há pivôs confirmados suficientes para estrutura de mercado.",
            trading_date=trading_day, daily_bias=daily_bias,
        )
    higher_high = swing_highs[-1][1] > swing_highs[-2][1]
    higher_low = swing_lows[-1][1] > swing_lows[-2][1]
    bos = _bullish_bos(closed_15m, swing_highs)
    bullish_structure = (higher_high and higher_low) or bos is not None
    if not bullish_structure:
        return _hold(
            "Estrutura de 15m sem HH/HL ou quebra de estrutura compradora confirmada.",
            trading_date=trading_day, daily_bias=daily_bias,
            higher_high=higher_high, higher_low=higher_low,
        )

    # Approximate the anchored range from the last confirmed low preceding the
    # latest confirmed swing high; candle OHLCV is not true trade-at-price data.
    latest_high_index = swing_highs[-1][0]
    preceding_lows = [point for point in swing_lows if point[0] < latest_high_index]
    profile_start = preceding_lows[-1][0] if preceding_lows else max(0, len(closed_15m) - 48)
    poc = volume_profile_poc(closed_15m, profile_start, len(closed_15m) - 1)
    if poc is None:
        return _hold(
            "Volume Profile/POC indisponível no movimento de referência.",
            trading_date=trading_day, daily_bias=daily_bias,
        )

    atr5 = _atr(closed_5m[-100:], 14)
    if atr5 <= 0:
        return _hold("ATR de 5m indisponível.", trading_date=trading_day)
    last_close = float(last_5m[4])
    recent_5m = closed_5m[-5:]
    tolerance = max(atr5 * 0.20, last_close * 0.00015)
    poc_reclaim = last_close > poc and min(float(candle[3]) for candle in recent_5m) <= poc + tolerance

    vwap_data = session_vwap_bands(closed_5m)
    if vwap_data is None:
        return _hold("VWAP diário indisponível.", trading_date=trading_day)
    vwap, vwap_upper, vwap_lower = vwap_data
    vwap_reclaim = last_close > vwap and (
        float(last_5m[3]) <= vwap + tolerance or float(previous_5m[4]) <= vwap
    )

    # A sweep needs a wick below a confirmed 15m low and a closed candle back above it.
    latest_swing_low_index, latest_swing_low = swing_lows[-1]
    sweep_start = max(latest_swing_low_index + 1, len(closed_15m) - 8)
    sweep_candidates = closed_15m[sweep_start:]
    liquidity_sweep = any(
        float(candle[3]) < latest_swing_low and float(candle[4]) > latest_swing_low
        for candle in sweep_candidates
    )

    ob_zone = _order_block(closed_15m, bos)
    order_block_retest = False
    if ob_zone:
        ob_low, ob_high = ob_zone
        order_block_retest = (
            float(last_5m[3]) <= ob_high + tolerance
            and float(last_5m[2]) >= ob_low
            and last_close > ob_high
        )

    bullish_reversal = (
        float(last_5m[4]) > float(last_5m[1])
        and float(last_5m[4]) > float(previous_5m[2])
        and float(last_5m[1]) <= max(float(previous_5m[1]), float(previous_5m[4]))
    )

    confluences = {
        "daily_sma50_bias": daily_bias == "LONG",
        "market_structure_hh_hl_or_bos": bullish_structure,
        "liquidity_sweep": liquidity_sweep,
        "volume_profile_poc_reclaim": poc_reclaim,
        "vwap_reclaim": vwap_reclaim,
        "supply_demand_order_block_retest": order_block_retest,
    }
    score = sum(bool(value) for value in confluences.values())
    if score < MIN_CONFLUENCE_SCORE:
        return _hold(
            "Confluência insuficiente: exige pelo menos 4 de 6 confirmações.",
            trading_date=trading_day, daily_bias=daily_bias, confluence_score=score,
            confluences=confluences, poc=poc, vwap=vwap,
            vwap_upper=vwap_upper, vwap_lower=vwap_lower,
            liquidity_sweep=liquidity_sweep, order_block=ob_zone,
        )
    if not bullish_reversal or not (poc_reclaim or vwap_reclaim):
        return _hold(
            "Aguardando candle comprador de 5m e retomada do POC ou VWAP.",
            trading_date=trading_day, daily_bias=daily_bias, confluence_score=score,
            confluences=confluences, poc=poc, vwap=vwap,
            vwap_upper=vwap_upper, vwap_lower=vwap_lower,
            liquidity_sweep=liquidity_sweep, order_block=ob_zone,
        )

    recent_structure_low = min(float(candle[3]) for candle in closed_5m[-8:])
    structural_low = min(latest_swing_low, recent_structure_low)
    if ob_zone:
        structural_low = min(structural_low, ob_zone[0])
    stop = structural_low - STOP_ATR_BUFFER * atr5
    risk = last_close - stop
    if risk <= 0:
        return _hold("Stop estrutural inválido; entrada bloqueada.", trading_date=trading_day)

    overhead_liquidity = sorted(price for _, price in swing_highs if price > last_close)
    target = overhead_liquidity[0] if overhead_liquidity else last_close + 2.0 * risk
    reward = target - last_close
    reward_risk = reward / risk if risk > 0 else 0.0
    if reward <= 0 or reward_risk < MIN_REWARD_RISK:
        return _hold(
            "Próxima liquidez acima não oferece risco/retorno mínimo de 1:1.5.",
            trading_date=trading_day, daily_bias=daily_bias,
            confluence_score=score, reward_risk=reward_risk,
            stop_price=stop, target_price=target, poc=poc, vwap=vwap,
            confluences=confluences,
        )

    setup_type = (
        "ACCUMULATION_MANIPULATION_DISTRIBUTION" if liquidity_sweep and poc_reclaim
        else "BOS_POC_PULLBACK" if bos or poc_reclaim
        else "VWAP_PULLBACK_CONTINUATION"
    )
    return {
        "signal": "BUY",
        "reason": f"Neo Wilder BTC spot: {score}/6 confluências; estrutura compradora, candle 5m confirmado e retomada de valor.",
        "setup_type": setup_type,
        "entry_price": last_close,
        "stop_price": stop,
        "target_price": target,
        "risk_distance": risk,
        "reward_distance": reward,
        "reward_risk": reward_risk,
        "atr14": atr5,
        "daily_atr14": daily_atr14,
        "daily_sma50": daily_sma50,
        "daily_bias": daily_bias,
        "poc": poc,
        "vwap": vwap,
        "vwap_upper": vwap_upper,
        "vwap_lower": vwap_lower,
        "liquidity_sweep": liquidity_sweep,
        "order_block": ob_zone,
        "bullish_structure": bullish_structure,
        "confluence_score": score,
        "confluences": confluences,
        "fair_price": poc,
        "trading_date": trading_day,
        "session_id": trading_day,
    }
