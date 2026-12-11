"""Fair Pricing adaptation for BTC/USD spot, based on the linked JJ Simon video.

Important differences from the source method:
- The video trades NASDAQ futures; this bot trades BTC/USD spot.
- Spot is long-only here, so short/reversion-down entries are intentionally skipped.
- Session anchors are adapted for 24/7 crypto. Asia 19:00 ET is an explicit proxy,
  while New York 09:30 ET and New York PM 14:00 ET follow the discussed opens.
- News-calendar repricing and discretionary judgment are not automated in this version.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from typing import Any

NEW_YORK = ZoneInfo("America/New_York")
SESSION_OPENS = (
    (19, 0, "ASIA_PROXY"),
    (9, 30, "NEW_YORK_OPEN"),
    (14, 0, "NEW_YORK_PM"),
)
SESSION_MINUTES = 90
CONTINUATION_MINUTES = 5
BIAS_SHORT_HOURS = 6
BIAS_LONG_HOURS = 12
MIN_REWARD_RISK = 1.5
FAIR_VALUE_CAPTURE = 0.80


def _session_for_bar(last_closed_open_ms: int, candles: list[list[Any]]) -> dict[str, Any] | None:
    """Find the latest configured session open and its opening candle."""
    bar_close_ms = last_closed_open_ms + 60_000
    now_et = datetime.fromtimestamp(bar_close_ms / 1000, tz=timezone.utc).astimezone(NEW_YORK)
    candidates: list[tuple[datetime, str]] = []
    for day_offset in (0, 1, 2):
        day = (now_et - timedelta(days=day_offset)).date()
        for hour, minute, label in SESSION_OPENS:
            start = datetime(day.year, day.month, day.day, hour, minute, tzinfo=NEW_YORK)
            if start <= now_et:
                candidates.append((start, label))
    if not candidates:
        return None
    start, label = max(candidates, key=lambda item: item[0])
    elapsed_seconds = (now_et - start).total_seconds()
    elapsed_minutes = int(elapsed_seconds // 60)
    if elapsed_minutes < 1 or elapsed_minutes >= SESSION_MINUTES:
        return None
    start_ms = int(start.astimezone(timezone.utc).timestamp() * 1000)
    index_by_ts = {int(row[0]): i for i, row in enumerate(candles)}
    open_index = index_by_ts.get(start_ms)
    if open_index is None:
        return None
    session_id = start.strftime("%Y-%m-%dT%H:%M%z") + ":" + label
    return {
        "session_id": session_id,
        "session_name": label,
        "session_open_ms": start_ms,
        "session_open_price": float(candles[open_index][1]),
        "elapsed_minutes": elapsed_minutes,
        "open_index": open_index,
        "window_end": (start + timedelta(minutes=SESSION_MINUTES)).isoformat(),
    }


def _atr(candles: list[list[Any]], period: int = 14) -> float:
    if len(candles) < period + 1:
        return 0.0
    ranges = []
    for i in range(1, len(candles)):
        high = float(candles[i][2])
        low = float(candles[i][3])
        previous_close = float(candles[i - 1][4])
        ranges.append(max(high - low, abs(high - previous_close), abs(low - previous_close)))
    value = sum(ranges[:period]) / period
    for current in ranges[period:]:
        value = (value * (period - 1) + current) / period
    return value


def _hold(reason: str, **details: Any) -> dict[str, Any]:
    return {"signal": "HOLD", "reason": reason, **details}


def analyze(closed_1m: list[list[Any]], closed_5m: list[list[Any]]) -> dict[str, Any]:
    """Return one fully closed-candle BTC/USD spot signal, otherwise HOLD."""
    if len(closed_1m) < 722 or len(closed_5m) < 60:
        return _hold("Aguardando histórico suficiente: 12 horas de candles de 1 minuto.")
    if not closed_1m or not closed_5m:
        return _hold("Sem candles fechados.")

    last = closed_1m[-1]
    previous = closed_1m[-2]
    price = float(last[4])
    if price <= 0:
        return _hold("Preço inválido.")

    session = _session_for_bar(int(last[0]), closed_1m)
    if session is None:
        return _hold("Fora das janelas de 90 minutos da estratégia Fair Pricing.")

    close_6h_ago = float(closed_1m[-1 - BIAS_SHORT_HOURS * 60][4])
    close_12h_ago = float(closed_1m[-1 - BIAS_LONG_HOURS * 60][4])
    move_6h = price / close_6h_ago - 1.0 if close_6h_ago > 0 else 0.0
    move_12h = price / close_12h_ago - 1.0 if close_12h_ago > 0 else 0.0
    if move_6h < 0 and move_12h < 0:
        bias = "LONG"
    elif move_6h > 0 and move_12h > 0:
        bias = "SHORT"
    else:
        bias = "NEUTRAL"

    fair_price = float(session["session_open_price"])
    atr14 = _atr(closed_1m[-100:])
    if atr14 <= 0:
        return _hold("ATR insuficiente para definir stop estrutural.", **session)

    current_open = float(last[1])
    current_high = float(last[2])
    current_low = float(last[3])
    previous_open = float(previous[1])
    previous_close = float(previous[4])
    previous_high = float(previous[2])
    body_now = abs(float(last[4]) - current_open)
    body_previous = abs(previous_close - previous_open)

    # Opening continuation: first five minutes only; opening-candle colour
    # aligns with inverse 6-12h bias and breaks prior structure.
    open_index = int(session["open_index"])
    if int(session["elapsed_minutes"]) <= CONTINUATION_MINUTES and bias == "LONG":
        opening = closed_1m[open_index]
        earlier = closed_1m[max(0, open_index - 5):open_index]
        opening_green = float(opening[4]) > float(opening[1])
        prior_high = max((float(c[2]) for c in earlier), default=0.0)
        breaks_structure = prior_high > 0 and float(opening[2]) > prior_high
        confirms = price > float(opening[2]) and price > current_open
        if opening_green and breaks_structure and confirms:
            stop = min(float(opening[3]), current_low) - 0.15 * atr14
            risk = price - stop
            target = price + MIN_REWARD_RISK * risk
            if risk > 0:
                return {
                    "signal": "BUY", "reason": "Continuação da abertura de sessão alinhada ao viés inverso de 6–12h.",
                    "setup_type": "OPENING_CONTINUATION", "entry_price": price,
                    "stop_price": stop, "target_price": target, "atr14": atr14,
                    "risk_distance": risk, "reward_distance": target - price,
                    "reward_risk": (target - price) / risk, "fair_price": fair_price,
                    "bias": bias, "move_6h_pct": move_6h * 100,
                    "move_12h_pct": move_12h * 100, **session,
                }

    # This worker is spot-only. Reversion entries are allowed only when price
    # is below fair value and the 6h/12h move supports a long reversion.
    if bias != "LONG":
        return _hold("Viés de 6–12h não favorece uma compra spot de reversão.",
                     fair_price=fair_price, bias=bias, move_6h_pct=move_6h * 100,
                     move_12h_pct=move_12h * 100, **session)
    if price >= fair_price:
        return _hold("Preço está na/ acima do fair price; a reversão exigiria short, indisponível no BTC/USD spot.",
                     fair_price=fair_price, bias=bias, **session)

    # Bullish displacement: larger body than prior candle, closing above prior high.
    displacement = (
        float(last[4]) > current_open
        and body_now > body_previous
        and float(last[4]) > previous_high
    )

    # Break of structure: a confirmed local swing high followed by close above it.
    structure_break = False
    pivot_index = len(closed_1m) - 2
    if pivot_index >= 2:
        pivot = closed_1m[pivot_index]
        left = closed_1m[pivot_index - 1]
        right = closed_1m[pivot_index + 1]
        structure_break = (
            float(pivot[2]) > float(left[2])
            and float(pivot[2]) >= float(right[2])
            and price > float(pivot[2])
        )

    setup_type = "REVERSION_DISPLACEMENT" if displacement else (
        "REVERSION_BREAK_OF_STRUCTURE" if structure_break else ""
    )
    if not setup_type:
        return _hold("Aguardando candle de displacement ou rompimento de estrutura para voltar ao fair price.",
                     fair_price=fair_price, bias=bias, **session)

    target = price + (fair_price - price) * FAIR_VALUE_CAPTURE
    recent_low = min(float(c[3]) for c in closed_1m[-4:])
    stop = recent_low - 0.15 * atr14
    risk = price - stop
    reward = target - price
    if risk <= 0 or reward <= 0 or reward / risk < MIN_REWARD_RISK:
        return _hold("Distância ao fair price não oferece pelo menos 1:1.5 após stop estrutural.",
                     fair_price=fair_price, stop_price=stop, target_price=target,
                     reward_risk=(reward / risk if risk > 0 else 0), bias=bias, **session)

    return {
        "signal": "BUY", "reason": "Reversão spot para o fair price com entrada de " + setup_type + ".",
        "setup_type": setup_type, "entry_price": price,
        "stop_price": stop, "target_price": target, "atr14": atr14,
        "risk_distance": risk, "reward_distance": reward,
        "reward_risk": reward / risk, "fair_price": fair_price, "bias": bias,
        "move_6h_pct": move_6h * 100, "move_12h_pct": move_12h * 100,
        **session,
    }
