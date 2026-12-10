"""Long-only Turtle Trading signal for spot BTC.

Uses completed OHLCV candles. Entry: close breaks the prior N-bar high.
Initial protective stop: 2 x Wilder ATR(20) below entry. Exit: close breaks
the prior M-bar low. This is a transparent Turtle-style adaptation, not a
claim to reproduce every original Turtle rule or position-sizing convention.
"""
from math import isfinite


def _atr(rows, period):
    if len(rows) < period + 1:
        return None
    true_ranges = []
    for i, row in enumerate(rows):
        high, low, close = float(row[2]), float(row[3]), float(row[4])
        if i == 0:
            tr = high - low
        else:
            prev_close = float(rows[i - 1][4])
            tr = max(high - low, abs(high - prev_close), abs(low - prev_close))
        true_ranges.append(tr)
    value = sum(true_ranges[1:period + 1]) / period
    for tr in true_ranges[period + 1:]:
        value = (value * (period - 1) + tr) / period
    return value


def evaluate(closed_candles, entry_period=20, exit_period=10, atr_period=20, stop_atr=2.0):
    rows = list(closed_candles or [])
    if entry_period < 2 or exit_period < 2 or atr_period < 2 or stop_atr <= 0:
        raise ValueError("Turtle periods must be >= 2 and stop_atr must be positive.")
    needed = max(entry_period, exit_period, atr_period) + 1
    if len(rows) < needed:
        return {
            "signal": "WAIT", "ready": False, "confirmed": True,
            "reason": f"Turtle: needs {needed} completed candles; received {len(rows)}.",
        }

    normalized = []
    for row in rows:
        if len(row) < 6:
            raise ValueError("Turtle requires OHLCV rows with six fields.")
        ts, open_, high, low, close, volume = row[:6]
        vals = [float(open_), float(high), float(low), float(close), float(volume or 0)]
        if not all(isfinite(x) for x in vals):
            raise ValueError("Turtle received non-finite OHLCV values.")
        o, h, lo, c, vol = vals
        if min(o, h, lo, c) <= 0 or h < max(o, c, lo) or lo > min(o, c) or vol < 0:
            raise ValueError("Turtle received invalid OHLCV values.")
        normalized.append((int(ts), o, h, lo, c, vol))

    prior_entry_high = max(r[2] for r in normalized[-entry_period-1:-1])
    prior_exit_low = min(r[3] for r in normalized[-exit_period-1:-1])
    atr = _atr(normalized, atr_period)
    close = normalized[-1][4]
    if close > prior_entry_high:
        signal, reason = "BUY", (
            f"Turtle BUY: completed close broke above the prior {entry_period}-candle high."
        )
    elif close < prior_exit_low:
        signal, reason = "SELL", (
            f"Turtle SELL/exit: completed close broke below the prior {exit_period}-candle low."
        )
    else:
        signal, reason = "WAIT", "Turtle WAIT: no confirmed Donchian breakout or exit."
    return {
        "signal": signal, "ready": True, "confirmed": True,
        "entry_period": entry_period, "exit_period": exit_period,
        "atr_period": atr_period, "stop_atr": stop_atr, "atr": atr,
        "prior_entry_high": prior_entry_high, "prior_exit_low": prior_exit_low,
        "close": close, "stop_distance": stop_atr * atr,
        "reason": reason, "candle_time": int(normalized[-1][0] / 1000),
    }
