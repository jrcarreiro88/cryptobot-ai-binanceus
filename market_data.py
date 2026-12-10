"""Validation and diagnostics for exchange OHLCV feeds.

Zero-volume candles are measured, not rejected: they can be legitimate when no
trade occurs during an interval. Malformed, unordered, duplicated, future, or
stale candles fail closed before they reach the strategy.
"""
from math import isfinite
import time

_TIMEFRAME_MS = {
    "1m": 60_000,
    "3m": 180_000,
    "5m": 300_000,
    "15m": 900_000,
    "30m": 1_800_000,
    "1h": 3_600_000,
    "2h": 7_200_000,
    "4h": 14_400_000,
    "6h": 21_600_000,
    "8h": 28_800_000,
    "12h": 43_200_000,
    "1d": 86_400_000,
}


def diagnose_ohlcv(candles, timeframe, now_ms=None):
    """Return feed quality metrics; never treats zero volume alone as corruption."""
    interval_ms = _TIMEFRAME_MS.get(timeframe)
    if interval_ms is None:
        raise ValueError("Unsupported OHLCV timeframe: " + str(timeframe))

    rows = list(candles or [])
    now_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
    problems = []
    if not rows:
        return {
            "valid": False, "problems": ["empty_feed"], "bars": 0,
            "zero_volume_bars": 0, "nonzero_volume_bars": 0,
            "missing_intervals": 0, "latest_age_seconds": float("inf"),
        }

    timestamps = []
    valid_rows = []
    for index, row in enumerate(rows):
        if len(row) < 6:
            problems.append("row_%d_missing_ohlcv_fields" % index)
            continue
        try:
            timestamp = int(row[0])
            values = [float(value or 0.0) for value in row[1:6]]
        except (TypeError, ValueError, OverflowError):
            problems.append("row_%d_non_numeric_ohlcv" % index)
            continue
        if not all(isfinite(value) for value in values):
            problems.append("row_%d_non_finite_ohlcv" % index)
            continue
        open_, high, low, close, volume = values
        if high < max(open_, close, low) or low > min(open_, close, high):
            problems.append("row_%d_invalid_ohlc_range" % index)
            continue
        if volume < 0:
            problems.append("row_%d_negative_volume" % index)
            continue
        timestamps.append(timestamp)
        valid_rows.append((timestamp, volume))

    if len(valid_rows) != len(rows):
        pass
    for previous, current in zip(timestamps, timestamps[1:]):
        if current == previous:
            problems.append("duplicate_timestamp")
        elif current < previous:
            problems.append("out_of_order_timestamp")

    latest_timestamp = timestamps[-1] if timestamps else None
    latest_age_ms = now_ms - latest_timestamp if latest_timestamp is not None else None
    if latest_age_ms is not None and latest_age_ms < -interval_ms:
        problems.append("future_timestamp")
    if latest_age_ms is not None and latest_age_ms > interval_ms * 2:
        problems.append("stale_feed")

    recent = valid_rows[-100:]
    missing_intervals = 0
    for (previous, _), (current, _) in zip(recent, recent[1:]):
        delta = current - previous
        if delta > interval_ms:
            missing_intervals += max(1, delta // interval_ms - 1)

    zero_volume = sum(1 for _, volume in recent if volume == 0)
    nonzero_volume = len(recent) - zero_volume
    return {
        "valid": not problems,
        "problems": sorted(set(problems)),
        "bars": len(rows),
        "zero_volume_bars": zero_volume,
        "nonzero_volume_bars": nonzero_volume,
        "missing_intervals": missing_intervals,
        "latest_age_seconds": (
            max(0.0, latest_age_ms / 1000.0) if latest_age_ms is not None else float("inf")
        ),
    }
