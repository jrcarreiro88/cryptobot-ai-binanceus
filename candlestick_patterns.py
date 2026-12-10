"""Context-aware Japanese candlestick pattern recognition.

Recognizes common single-, two-, three-, four- and five-candle formations.
This is an explanatory research layer, not an independent BUY/SELL strategy.
Pass completed candles only. Accepts CCXT OHLCV arrays or OHLCV mappings.
"""
from __future__ import annotations
from typing import Any, Iterable


def _bar(row: Any) -> dict[str, float]:
    if isinstance(row, dict):
        result = {k: float(row[k]) for k in ("open", "high", "low", "close")}
        result["volume"] = float(row.get("volume", 0) or 0)
        result["timestamp"] = float(row.get("timestamp", row.get("time", 0)) or 0)
    else:
        result = {
            "timestamp": float(row[0]), "open": float(row[1]), "high": float(row[2]),
            "low": float(row[3]), "close": float(row[4]),
            "volume": float(row[5] or 0) if len(row) > 5 else 0.0,
        }
    o, h, low, close = (result[k] for k in ("open", "high", "low", "close"))
    if min(o, h, low, close) <= 0 or h < max(o, close, low) or low > min(o, close):
        raise ValueError("Invalid OHLC candle: high/low do not contain open and close.")
    span = max(h - low, abs(close) * 1e-12, 1e-12)
    top, bottom = max(o, close), min(o, close)
    result.update({
        "span": span, "body": abs(close - o), "body_top": top, "body_bottom": bottom,
        "upper": max(0.0, h - top), "lower": max(0.0, bottom - low),
        "bull": close > o, "bear": close < o,
        "body_ratio": abs(close - o) / span,
        "upper_ratio": max(0.0, h - top) / span,
        "lower_ratio": max(0.0, bottom - low) / span,
    })
    return result


def _trend_before(bars: list[dict[str, float]], start: int) -> str:
    prior = bars[max(0, start - 6):start]
    if len(prior) < 3:
        return "unknown"
    first, last = prior[0]["close"], prior[-1]["close"]
    change = (last - first) / max(first, 1e-12)
    return "uptrend" if change >= 0.002 else "downtrend" if change <= -0.002 else "sideways"


def _gap_up(a: dict[str, float], b: dict[str, float]) -> bool:
    return b["low"] > a["high"]


def _gap_down(a: dict[str, float], b: dict[str, float]) -> bool:
    return b["high"] < a["low"]


def detect_patterns(candles: Iterable[Any]) -> list[dict[str, Any]]:
    """Detect formations at the end of a completed OHLCV sequence.

    Gap patterns require genuine non-overlap between candle ranges. They will be
    uncommon on continuously traded crypto markets. Pattern hits have no calibrated
    probability and never authorize a trade on their own.
    """
    raw = list(candles)
    if not raw:
        return []
    bars = [_bar(row) for row in raw]
    n = len(bars)
    found: dict[str, dict[str, Any]] = {}

    def add(name: str, bias: str, family: str, count: int, description: str,
            confirmation: bool = True) -> None:
        if name in found:
            return
        found[name] = {
            "name": name, "bias": bias, "family": family, "bars": count,
            "context": _trend_before(bars, max(0, n - count)),
            "requires_confirmation": confirmation,
            "description": description, "trade_signal": False,
        }

    c = bars[-1]
    p = bars[-2] if n >= 2 else None
    q = bars[-3] if n >= 3 else None
    doji = c["body_ratio"] <= 0.08
    eps = max(c["span"], p["span"] if p else 0.0) * 0.08

    # One-candle shapes.
    if doji:
        add("doji", "neutral", "indecision", 1,
            "Open and close are nearly equal; the candle shows indecision.")
        if c["lower_ratio"] >= 0.60 and c["upper_ratio"] <= 0.12:
            add("dragonfly_doji", "context_dependent", "indecision", 1,
                "Doji with a long lower shadow and almost no upper shadow.")
        if c["upper_ratio"] >= 0.60 and c["lower_ratio"] <= 0.12:
            add("gravestone_doji", "context_dependent", "indecision", 1,
                "Doji with a long upper shadow and almost no lower shadow.")
        if c["upper_ratio"] >= 0.30 and c["lower_ratio"] >= 0.30:
            add("long_legged_doji", "neutral", "indecision", 1,
                "Doji with long shadows on both sides.")
        if c["upper_ratio"] >= 0.40 and c["lower_ratio"] >= 0.40:
            add("rickshaw_man", "neutral", "indecision", 1,
                "Long-legged doji with the body near the range midpoint.")
    elif c["body_ratio"] <= 0.30 and c["upper_ratio"] >= 0.20 and c["lower_ratio"] >= 0.20:
        add("spinning_top", "neutral", "indecision", 1,
            "Small body and shadows on both sides.")
        if c["upper_ratio"] >= 0.35 and c["lower_ratio"] >= 0.35:
            add("high_wave", "neutral", "indecision", 1,
                "Small body with unusually long shadows on both sides.")

    if c["body_ratio"] >= 0.70:
        add("long_line", "bullish" if c["bull"] else "bearish", "one_candle", 1,
            "Large real body relative to the high-low range.", False)
    if c["body_ratio"] <= 0.10 and not doji:
        add("short_line", "neutral", "one_candle", 1,
            "Very short real body relative to the full range.")
    if c["body_ratio"] >= 0.90:
        add("bullish_marubozu" if c["bull"] else "bearish_marubozu",
            "bullish" if c["bull"] else "bearish", "one_candle", 1,
            "The real body occupies almost the entire candle range.", False)
    if c["body_ratio"] >= 0.60 and c["bull"] and c["lower_ratio"] <= 0.10:
        add("bullish_closing_marubozu", "bullish", "one_candle", 1,
            "Strong bullish body closing near the high.", False)
    if c["body_ratio"] >= 0.60 and c["bear"] and c["upper_ratio"] <= 0.10:
        add("bearish_closing_marubozu", "bearish", "one_candle", 1,
            "Strong bearish body closing near the low.", False)
    if c["body_ratio"] >= 0.65 and c["bull"] and c["lower_ratio"] <= 0.12:
        add("bullish_belt_hold", "bullish", "one_candle", 1,
            "Long bullish candle opening near its low.")
    if c["body_ratio"] >= 0.65 and c["bear"] and c["upper_ratio"] <= 0.12:
        add("bearish_belt_hold", "bearish", "one_candle", 1,
            "Long bearish candle opening near its high.")

    lower_rejection = (c["body_ratio"] <= 0.40 and
                       c["lower"] >= 2 * max(c["body"], c["span"] * 0.015) and
                       c["upper"] <= max(c["body"] * 0.35, c["span"] * 0.05))
    upper_rejection = (c["body_ratio"] <= 0.40 and
                       c["upper"] >= 2 * max(c["body"], c["span"] * 0.015) and
                       c["lower"] <= max(c["body"] * 0.35, c["span"] * 0.05))
    trend = _trend_before(bars, n - 1)
    if lower_rejection:
        name = "hammer" if trend == "downtrend" else "hanging_man" if trend == "uptrend" else "hammer_like"
        bias = "bullish" if name == "hammer" else "bearish" if name == "hanging_man" else "context_dependent"
        add(name, bias, "one_candle_reversal", 1,
            "Small body, long lower shadow and short upper shadow; trend assigns the pattern name.")
        if c["lower"] >= 3 * max(c["body"], c["span"] * 0.015):
            add("takuri", "context_dependent", "one_candle_reversal", 1,
                "Exceptionally long lower-shadow rejection.")
    if upper_rejection:
        name = "inverted_hammer" if trend == "downtrend" else "shooting_star" if trend == "uptrend" else "inverted_hammer_like"
        bias = "bullish" if name == "inverted_hammer" else "bearish" if name == "shooting_star" else "context_dependent"
        add(name, bias, "one_candle_reversal", 1,
            "Small body, long upper shadow and short lower shadow; trend assigns the pattern name.")

    # Two-candle patterns.
    if p is not None:
        midpoint = (p["open"] + p["close"]) / 2
        body_inside_p = (c["body_bottom"] >= p["body_bottom"] - eps and
                         c["body_top"] <= p["body_top"] + eps)
        tolerance = max((p["span"] + c["span"]) * 0.05, p["close"] * 0.0005)
        if p["bear"] and c["bull"] and c["body_bottom"] <= p["body_bottom"] + eps and c["body_top"] >= p["body_top"] - eps:
            add("bullish_engulfing", "bullish", "two_candle_reversal", 2,
                "Bullish real body engulfs the preceding bearish real body.")
        if p["bull"] and c["bear"] and c["body_bottom"] <= p["body_bottom"] + eps and c["body_top"] >= p["body_top"] - eps:
            add("bearish_engulfing", "bearish", "two_candle_reversal", 2,
                "Bearish real body engulfs the preceding bullish real body.")
        if body_inside_p and p["body"] >= c["body"] * 1.15 and p["bull"] != c["bull"]:
            if doji:
                add("harami_cross", "context_dependent", "two_candle_reversal", 2,
                    "A doji is contained within the prior long real body.")
            else:
                name = "bullish_harami" if p["bear"] else "bearish_harami"
                add(name, "bullish" if p["bear"] else "bearish", "two_candle_reversal", 2,
                    "Small opposite-colour body is contained inside the previous real body.")
        if p["bear"] and c["bull"] and c["open"] <= p["close"] + eps and c["close"] > midpoint and c["close"] < p["open"]:
            add("piercing_line", "bullish", "two_candle_reversal", 2,
                "Bullish candle recovers above the prior bearish body's midpoint.")
        if p["bull"] and c["bear"] and c["open"] >= p["close"] - eps and c["close"] < midpoint and c["close"] > p["open"]:
            add("dark_cloud_cover", "bearish", "two_candle_reversal", 2,
                "Bearish candle closes below the prior bullish body's midpoint.")
        if p["bear"] and c["bull"] and abs(p["low"] - c["low"]) <= tolerance:
            add("tweezer_bottom", "bullish", "two_candle_reversal", 2,
                "Two adjacent lows form a similar price floor.")
        if p["bull"] and c["bear"] and abs(p["high"] - c["high"]) <= tolerance:
            add("tweezer_top", "bearish", "two_candle_reversal", 2,
                "Two adjacent highs form a similar price ceiling.")
        if c["high"] < p["high"] and c["low"] > p["low"]:
            add("inside_bar", "neutral", "range_compression", 2,
                "The latest candle is fully contained in the previous range.", False)
        if c["high"] > p["high"] and c["low"] < p["low"]:
            add("outside_bar", "context_dependent", "range_expansion", 2,
                "The latest candle breaks both the previous high and low.")
        if p["bear"] and c["bear"] and body_inside_p and c["body"] < p["body"] * 0.60:
            add("homing_pigeon", "bullish", "two_candle_reversal", 2,
                "Smaller bearish body is contained within the previous bearish body.")
        if p["bear"] and c["bear"] and abs(p["close"] - c["close"]) <= tolerance:
            add("matching_low", "context_dependent", "two_candle", 2,
                "Two bearish candles close at nearly the same level.")
        if p["bull"] and c["bull"] and abs(p["close"] - c["close"]) <= tolerance:
            add("matching_high", "context_dependent", "two_candle", 2,
                "Two bullish candles close at nearly the same level.")
        if p["bull"] != c["bull"] and abs(p["close"] - c["close"]) <= tolerance:
            add("counterattack_lines", "context_dependent", "two_candle", 2,
                "Opposite-colour candles close at almost the same price.")
        if abs(p["open"] - c["open"]) <= tolerance and p["bull"] != c["bull"]:
            add("separating_lines", "continuation", "two_candle_continuation", 2,
                "Opposite-colour candles share a similar opening price.", False)
        if p["body_ratio"] >= 0.65 and doji and (_gap_up(p, c) or _gap_down(p, c)):
            add("doji_star", "context_dependent", "two_candle_reversal", 2,
                "A doji gaps away from a long real body.")
        if p["body_ratio"] >= 0.70 and c["body_ratio"] >= 0.70 and p["bull"] != c["bull"] and (_gap_up(p, c) or _gap_down(p, c)):
            add("kicking", "bullish" if c["bull"] else "bearish", "two_candle_reversal", 2,
                "Opposite long-bodied candles are separated by a genuine price gap.")
        if p["bear"] and c["bull"] and c["close"] > p["body_bottom"] and c["close"] < midpoint:
            add("thrusting", "bearish", "two_candle_continuation", 2,
                "Bullish recovery enters the previous bearish body but does not reach its midpoint.", False)
        if p["bear"] and c["bull"] and c["close"] <= p["body_bottom"] + eps:
            add("in_neck", "bearish", "two_candle_continuation", 2,
                "Bullish candle closes near the previous bearish low.", False)
        if p["bear"] and c["bull"] and c["close"] > p["low"] and c["close"] <= p["body_bottom"]:
            add("on_neck", "bearish", "two_candle_continuation", 2,
                "Bullish candle closes slightly into the prior bearish body.", False)

    # Three-candle patterns.
    if q is not None and p is not None:
        a, b, z = q, p, c
        midpoint = (a["open"] + a["close"]) / 2
        b_inside_a = (b["body_bottom"] >= a["body_bottom"] - eps and
                      b["body_top"] <= a["body_top"] + eps)
        mid_small = b["body"] <= max(a["body"] * 0.60, b["span"] * 0.12)
        if a["bear"] and mid_small and z["bull"] and z["close"] > midpoint:
            add("morning_star", "bullish", "three_candle_reversal", 3,
                "Bearish long body, small middle candle, then bullish close above the first body's midpoint.")
            if b["body_ratio"] <= 0.08:
                add("morning_doji_star", "bullish", "three_candle_reversal", 3,
                    "Morning Star with a doji as the middle candle.")
        if a["bull"] and mid_small and z["bear"] and z["close"] < midpoint:
            add("evening_star", "bearish", "three_candle_reversal", 3,
                "Bullish long body, small middle candle, then bearish close below the first body's midpoint.")
            if b["body_ratio"] <= 0.08:
                add("evening_doji_star", "bearish", "three_candle_reversal", 3,
                    "Evening Star with a doji as the middle candle.")
        if all(x["body_ratio"] >= 0.45 for x in (a, b, z)) and all(x["bull"] for x in (a, b, z)) and z["close"] > b["close"] > a["close"]:
            add("three_white_soldiers", "bullish", "three_candle_reversal", 3,
                "Three strong bullish candles with progressively higher closes.")
        if all(x["body_ratio"] >= 0.45 for x in (a, b, z)) and all(x["bear"] for x in (a, b, z)) and z["close"] < b["close"] < a["close"]:
            add("three_black_crows", "bearish", "three_candle_reversal", 3,
                "Three strong bearish candles with progressively lower closes.")
        if a["bear"] and b_inside_a and b["body"] < a["body"] and z["bull"] and z["close"] > midpoint:
            add("three_inside_up", "bullish", "three_candle_reversal", 3,
                "Harami-like pause followed by bullish confirmation above the first body's midpoint.")
        if a["bull"] and b_inside_a and b["body"] < a["body"] and z["bear"] and z["close"] < midpoint:
            add("three_inside_down", "bearish", "three_candle_reversal", 3,
                "Harami-like pause followed by bearish confirmation below the first body's midpoint.")
        bull_engulf = a["bear"] and b["bull"] and b["body_bottom"] <= a["body_bottom"] + eps and b["body_top"] >= a["body_top"] - eps
        bear_engulf = a["bull"] and b["bear"] and b["body_bottom"] <= a["body_bottom"] + eps and b["body_top"] >= a["body_top"] - eps
        if bull_engulf and z["bull"] and z["close"] > b["close"]:
            add("three_outside_up", "bullish", "three_candle_reversal", 3,
                "Bullish engulfing followed by another higher close.")
        if bear_engulf and z["bear"] and z["close"] < b["close"]:
            add("three_outside_down", "bearish", "three_candle_reversal", 3,
                "Bearish engulfing followed by another lower close.")
        if all(x["bull"] for x in (a, b, z)) and z["close"] > b["close"] > a["close"] and z["body"] < b["body"] < a["body"] and z["upper"] > b["upper"]:
            add("advance_block", "bearish_warning", "three_candle_reversal", 3,
                "Rising bullish candles lose body strength and show increasing upper rejection.")
        if a["bull"] and b["bull"] and b["body"] >= a["body"] * 0.70 and z["body"] <= b["body"] * 0.40 and z["close"] >= b["close"]:
            add("deliberation", "bearish_warning", "three_candle_reversal", 3,
                "Two strong bullish candles are followed by a small pause near the high.")
        if all(x["body_ratio"] <= 0.10 for x in (a, b, z)):
            add("tri_star", "context_dependent", "three_candle_indecision", 3,
                "Three consecutive doji-like candles; context and breakout direction matter.")
        if a["bear"] and _gap_down(a, b) and b["body_ratio"] <= 0.10 and _gap_up(b, z) and z["bull"]:
            add("bullish_abandoned_baby", "bullish", "three_candle_reversal", 3,
                "Doji is isolated by genuine gaps after a decline.")
        if a["bull"] and _gap_up(a, b) and b["body_ratio"] <= 0.10 and _gap_down(b, z) and z["bear"]:
            add("bearish_abandoned_baby", "bearish", "three_candle_reversal", 3,
                "Doji is isolated by genuine gaps after an advance.")
        if _gap_up(a, b) and b["bull"] and z["bear"] and z["open"] < b["close"] and z["open"] > b["open"] and z["close"] > a["high"] and z["close"] < b["low"]:
            add("upside_tasuki_gap", "bullish", "three_candle_continuation", 3,
                "Bearish candle partly fills, but does not close, the preceding upside gap.", False)
        if _gap_down(a, b) and b["bear"] and z["bull"] and z["open"] > b["close"] and z["open"] < b["open"] and z["close"] < a["low"] and z["close"] > b["high"]:
            add("downside_tasuki_gap", "bearish", "three_candle_continuation", 3,
                "Bullish candle partly fills, but does not close, the preceding downside gap.", False)
        if a["bear"] and b["bull"] and z["bear"] and abs(a["close"] - z["close"]) <= max(a["span"], z["span"]) * 0.05:
            add("stick_sandwich", "bullish", "three_candle_reversal", 3,
                "A bullish candle is bracketed by bearish candles closing at similar prices.")

    # Four-candle three-line-strike reversals.
    if n >= 4:
        first, second, third, strike = bars[-4:]
        if all(x["bull"] for x in (first, second, third)) and strike["bear"] and strike["close"] <= first["open"] and strike["open"] >= third["close"] - eps:
            add("bearish_three_line_strike", "bearish", "four_candle_reversal", 4,
                "A bearish candle retraces the bodies of the preceding three bullish candles.")
        if all(x["bear"] for x in (first, second, third)) and strike["bull"] and strike["close"] >= first["open"] and strike["open"] <= third["close"] + eps:
            add("bullish_three_line_strike", "bullish", "four_candle_reversal", 4,
                "A bullish candle retraces the bodies of the preceding three bearish candles.")

    # Five-candle continuation patterns.
    if n >= 5:
        a, b, d, e, z = bars[-5:]
        pullback = [b, d, e]
        if a["bull"] and a["body_ratio"] >= 0.55 and all(x["bear"] for x in pullback):
            contained = all(x["high"] <= a["high"] and x["low"] >= a["low"] for x in pullback)
            small = all(x["body"] <= a["body"] * 0.55 for x in pullback)
            if contained and small and z["bull"] and z["close"] > a["close"]:
                add("rising_three_methods", "bullish", "five_candle_continuation", 5,
                    "Long bullish candle, three smaller contained pullbacks, then a higher bullish close.", False)
        if a["bear"] and a["body_ratio"] >= 0.55 and all(x["bull"] for x in pullback):
            contained = all(x["high"] <= a["high"] and x["low"] >= a["low"] for x in pullback)
            small = all(x["body"] <= a["body"] * 0.55 for x in pullback)
            if contained and small and z["bear"] and z["close"] < a["close"]:
                add("falling_three_methods", "bearish", "five_candle_continuation", 5,
                    "Long bearish candle, three smaller contained rallies, then a lower bearish close.", False)
        if a["bull"] and _gap_up(a, b) and all(x["body"] <= a["body"] * 0.55 for x in pullback) and z["bull"] and z["close"] > max(x["high"] for x in pullback):
            add("mat_hold", "bullish", "five_candle_continuation", 5,
                "Uptrend gaps higher, pauses in a smaller pullback, then resumes upward.", False)
        if a["bear"] and _gap_down(a, b) and all(x["body"] <= a["body"] * 0.55 for x in pullback) and z["bear"] and z["close"] < min(x["low"] for x in pullback):
            add("bearish_mat_hold", "bearish", "five_candle_continuation", 5,
                "Downtrend gaps lower, pauses in a smaller rally, then resumes downward.", False)

    return sorted(found.values(), key=lambda item: (item["bars"], item["name"]))


def qualify_directional_patterns(patterns: Iterable[dict[str, Any]]) -> dict[str, list[str]]:
    """Select contextual bull/bear formations eligible to support a multi-TF signal.

    Reversal patterns must follow the opposite prior trend. Continuation patterns
    must agree with the prior trend. Direction-neutral and context-dependent
    patterns never create directional votes. This function still does NOT decide
    whether to trade; bot.py applies price-action, volume, momentum and 4h/1h gates.
    """
    qualified = {"bullish": set(), "bearish": set()}
    for item in patterns:
        if not isinstance(item, dict):
            continue
        bias = item.get("bias")
        context = item.get("context")
        family = str(item.get("family") or "")
        if bias not in qualified:
            continue
        if "reversal" in family:
            required_context = "downtrend" if bias == "bullish" else "uptrend"
        elif "continuation" in family or family == "one_candle":
            required_context = "uptrend" if bias == "bullish" else "downtrend"
        else:
            continue
        if context == required_context:
            name = str(item.get("name") or "").strip()
            if name:
                qualified[bias].add(name)
    return {side: sorted(names) for side, names in qualified.items()}
