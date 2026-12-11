"""15-minute Opening Range Reversal adaptation for BTC/USD spot.

The source description is for XAUUSD and a market-session open. BTC trades 24/7,
so this version uses the 00:00 UTC daily candle as its explicit session anchor.
Spot supports long entries only; short signals are ignored.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

MIN_OPENING_RANGE_ATR = 0.25
MIN_REWARD_RISK = 1.5
STOP_ATR_BUFFER = 0.10


def _atr(candles: list[list[Any]], period: int = 14) -> float:
    if len(candles) < period + 1:
        return 0.0
    ranges: list[float] = []
    for i in range(1, len(candles)):
        high = float(candles[i][2])
        low = float(candles[i][3])
        previous_close = float(candles[i - 1][4])
        ranges.append(max(high - low, abs(high - previous_close), abs(low - previous_close)))
    value = sum(ranges[:period]) / period
    for current in ranges[period:]:
        value = ((period - 1) * value + current) / period
    return value


def _sma(values: list[float], period: int) -> float | None:
    if len(values) < period:
        return None
    return sum(values[-period:]) / period


def _hold(reason: str, **details: Any) -> dict[str, Any]:
    return {"signal": "HOLD", "reason": reason, **details}


def analyze(
    closed_5m: list[list[Any]],
    closed_15m: list[list[Any]],
    closed_1d: list[list[Any]],
) -> dict[str, Any]:
    """Return a signal using completed 5m, 15m and daily OHLCV bars.

    1) Daily close vs 50-day SMA establishes directional bias.
    2) The first 15m candle of the UTC day is the BTC session opening range.
    3) Its range must be at least 25% of 14-day ATR.
    4) A 5m bullish reversal must close above the previous candle's high.
    5) Long entries target the opening-range high; stop sits below the lower
       of the opening-range low and post-open sweep low, with a small ATR buffer.
    """
    if len(closed_5m) < 20 or len(closed_15m) < 2:
        return _hold("Aguardando candles intradiários fechados.")
    if len(closed_1d) < 51:
        return _hold("Aguardando 51 candles diários fechados para SMA50 e ATR14.")

    last5 = closed_5m[-1]
    previous5 = closed_5m[-2]
    last_open_ms = int(last5[0])
    trading_day = datetime.fromtimestamp(last_open_ms / 1000, tz=timezone.utc).date()
    trading_day_text = trading_day.isoformat()
    day_start_ms = int(datetime(trading_day.year, trading_day.month, trading_day.day,
                                tzinfo=timezone.utc).timestamp() * 1000)
    opening_15m = next((c for c in closed_15m if int(c[0]) == day_start_ms), None)
    if opening_15m is None:
        return _hold("Ainda não há histórico da primeira vela de 15 minutos UTC do dia.",
                     trading_date=trading_day_text)

    # Ensure the 15-minute opening bar has fully closed before using it.
    if last_open_ms < day_start_ms + 15 * 60_000:
        return _hold("Aguardando o fechamento da abertura de 15 minutos.",
                     trading_date=trading_day_text)

    daily_closes = [float(c[4]) for c in closed_1d]
    daily_sma50 = _sma(daily_closes, 50)
    daily_atr14 = _atr(closed_1d[-100:], 14)
    daily_close = daily_closes[-1]
    if daily_sma50 is None or daily_atr14 <= 0:
        return _hold("SMA50/ATR14 diário indisponível.", trading_date=trading_day_text)

    if daily_close > daily_sma50:
        bias = "LONG"
    elif daily_close < daily_sma50:
        bias = "SHORT"
    else:
        bias = "NEUTRAL"

    opening_high = float(opening_15m[2])
    opening_low = float(opening_15m[3])
    opening_range = opening_high - opening_low
    required_range = MIN_OPENING_RANGE_ATR * daily_atr14
    last_price = float(last5[4])
    if opening_range <= 0 or opening_range < required_range:
        return _hold(
            "Abertura de 15 minutos não alcançou 25% do ATR diário.",
            trading_date=trading_day_text, bias=bias, opening_range=opening_range,
            required_range=required_range, daily_atr14=daily_atr14,
        )

    if bias != "LONG":
        return _hold(
            "Viés diário não é comprador; venda a descoberto não está habilitada no BTC/USD spot.",
            trading_date=trading_day_text, bias=bias, daily_bias=bias,
            opening_range_high=opening_high, opening_range_low=opening_low,
            daily_sma50=daily_sma50,
        )

    # Only use 5m candles after the initial 15m opening range has completed.
    post_open = [c for c in closed_5m if int(c[0]) >= day_start_ms + 15 * 60_000]
    if len(post_open) < 2:
        return _hold("Aguardando candles de 5 minutos após a abertura.",
                     trading_date=trading_day_text, bias=bias)

    current = post_open[-1]
    previous = post_open[-2]
    current_open = float(current[1])
    current_high = float(current[2])
    current_low = float(current[3])
    current_close = float(current[4])
    previous_open = float(previous[1])
    previous_close = float(previous[4])
    previous_high = float(previous[2])

    # Bullish reversal/engulfing confirmation: positive body, closes above
    # the previous candle high, and takes back the prior candle body.
    bullish_reversal = (
        current_close > current_open
        and current_close > previous_high
        and current_open <= max(previous_open, previous_close)
    )
    if not bullish_reversal:
        return _hold(
            "Aguardando candle de reversão comprador no gráfico de 5 minutos.",
            trading_date=trading_day_text, bias=bias, opening_range_high=opening_high,
            opening_range_low=opening_low, daily_sma50=daily_sma50,
            opening_range=opening_range, required_range=required_range,
        )

    # Stop below the opening/sweep low. Include all post-open lows so a later
    # liquidity sweep is respected. Target is the opposite edge of the range.
    sweep_low = min(float(c[3]) for c in post_open)
    structural_low = min(opening_low, sweep_low)
    atr5 = _atr(closed_5m[-100:], 14)
    stop = structural_low - STOP_ATR_BUFFER * atr5
    target = opening_high
    risk = current_close - stop
    reward = target - current_close
    reward_risk = reward / risk if risk > 0 else 0.0

    if current_close >= opening_high or reward <= 0:
        return _hold(
            "Preço já alcançou ou ultrapassou a borda superior da abertura; entrada tardia bloqueada.",
            trading_date=trading_day_text, bias=bias, opening_range_high=opening_high,
            stop_price=stop, target_price=target,
        )
    if risk <= 0 or reward_risk < MIN_REWARD_RISK:
        return _hold(
            "A reversão não oferece relação risco/retorno mínima de 1:1.5 até a origem da abertura.",
            trading_date=trading_day_text, bias=bias, opening_range_high=opening_high,
            stop_price=stop, target_price=target, reward_risk=reward_risk,
        )

    return {
        "signal": "BUY",
        "reason": "Abertura de 15m válida, viés diário acima da SMA50 e reversão de 5m confirmada.",
        "setup_type": "OPENING_RANGE_REVERSAL",
        "entry_price": current_close,
        "stop_price": stop,
        "target_price": target,
        "risk_distance": risk,
        "reward_distance": reward,
        "reward_risk": reward_risk,
        "atr14": atr5,
        "daily_atr14": daily_atr14,
        "daily_sma50": daily_sma50,
        "daily_bias": bias,
        "opening_range_high": opening_high,
        "opening_range_low": opening_low,
        "opening_range": opening_range,
        "required_range": required_range,
        "sweep_low": sweep_low,
        "fair_price": opening_high,
        "trading_date": trading_day_text,
        "session_id": trading_day_text,
    }
