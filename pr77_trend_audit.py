"""PR #77: frozen BTC trend and structural-pullback audit on 4h and 1D.

Research-only: no live_trader imports, no credentials, and no order execution.
Primary dataset is Binance Vision BTCUSDT 4h; daily Binance Vision BTCUSDT 1D is a
separate secondary validation dataset. Both use SHA-256 checked archive ZIPs,
strict NO_IMPUTATION, a 1,000-candle warm-up per continuous segment, and
chronological 5-period WF + an independent final 20% holdout.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import math
import time
import zipfile
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import requests

from pine_scalping_strategy import _ema, _indicators
from pr75_guarded_mae_mfe import (
    fetch_binance_vision_dataset,
    normalize_spot_timestamp,
    _parse_checksum,
    _request_bytes,
    _iso_ms,
)

VISION_BASE = "https://data.binance.vision/data"
SYMBOL = "BTCUSDT"
INTERVALS_MS = {"4h": 14_400_000, "1d": 86_400_000}
VISION_START = date(2021, 1, 1)
WARMUP_BARS = 1_000
FEE_PER_SIDE = 0.0002
SLIPPAGE_PER_SIDE = 0.0005
ROUND_TRIP_BPS = 14.0
NOTIONAL_USD = 19.0
INITIAL_EQUITY_USD = 20.0
MIN_TRADES_PER_PERIOD = 20
PF_THRESHOLD = 1.25
MAX_DRAWDOWN_INITIAL_CAPITAL_PCT = 25.0
HORIZONS = (1, 3, 6, 12)
PERIOD_NAMES = ("WF_1", "WF_2", "WF_3", "WF_4", "WF_5", "HOLDOUT_20")

VARIANTS = {
    "TREND_DONCHIAN": {
        "stop_atr": 2.0,
        "trail_atr": 2.5,
        "target_atr": None,
        "family": "DONCHIAN_TREND",
    },
    "TREND_PULLBACK": {
        "stop_atr": 1.5,
        "trail_atr": None,
        "target_atr": 3.0,
        "family": "STRUCTURAL_PULLBACK",
    },
}


class PR77DataIntegrityError(RuntimeError):
    pass


def _parse_1d_vision_zip(payload: bytes) -> list[list[Any]]:
    rows: list[list[Any]] = []
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        names = [name for name in archive.namelist() if name.lower().endswith(".csv")]
        if len(names) != 1:
            raise PR77DataIntegrityError(
                f"Expected exactly one CSV in a Vision archive; found {names}."
            )
        with archive.open(names[0]) as stream:
            reader = csv.reader(io.TextIOWrapper(stream, encoding="utf-8-sig", newline=""))
            for line_number, fields in enumerate(reader, start=1):
                if not fields:
                    continue
                if line_number == 1 and not fields[0].strip().lstrip("-").isdigit():
                    continue
                if len(fields) != 12:
                    raise PR77DataIntegrityError(
                        f"{names[0]} line {line_number}: expected 12 kline columns, got {len(fields)}."
                    )
                open_ms = normalize_spot_timestamp(fields[0], "open_time")
                close_ms = normalize_spot_timestamp(fields[6], "close_time")
                if close_ms < open_ms or close_ms - open_ms > INTERVALS_MS["1d"]:
                    raise PR77DataIntegrityError(
                        f"Invalid daily open/close timestamp range in {names[0]} line {line_number}."
                    )
                row = [
                    open_ms, float(fields[1]), float(fields[2]), float(fields[3]),
                    float(fields[4]), float(fields[5]),
                ]
                if not all(math.isfinite(float(value)) for value in row[1:]):
                    raise PR77DataIntegrityError(
                        f"Non-finite OHLCV value in {names[0]} line {line_number}."
                    )
                if (
                    row[2] < max(row[1], row[4])
                    or row[3] > min(row[1], row[4])
                    or row[2] < row[3]
                    or row[5] < 0
                ):
                    raise PR77DataIntegrityError(
                        f"Invalid OHLCV structure in {names[0]} line {line_number}."
                    )
                rows.append(row)
    return rows


def fetch_verified_vision_1d_archive(
    archive_kind: str, period: str
) -> tuple[list[list[Any]] | None, dict[str, Any]]:
    if archive_kind not in ("monthly", "daily"):
        raise ValueError("archive_kind must be monthly or daily")
    stem = f"{SYMBOL}-1d-{period}"
    relative = f"spot/{archive_kind}/klines/{SYMBOL}/1d/{stem}.zip"
    zip_url = f"{VISION_BASE}/{relative}"
    payload = _request_bytes(zip_url, missing_ok=True)
    if payload is None:
        return None, {
            "archive": relative,
            "status": "MISSING",
            "checksum_validated": False,
        }
    checksum_payload = _request_bytes(zip_url + ".CHECKSUM")
    expected = _parse_checksum(checksum_payload or b"", stem + ".zip")
    actual = hashlib.sha256(payload).hexdigest()
    if actual != expected:
        raise PR77DataIntegrityError(
            f"SHA-256 mismatch for {stem}.zip: expected {expected}, got {actual}."
        )
    rows = _parse_1d_vision_zip(payload)
    return rows, {
        "archive": relative + ".zip",
        "checksum_url": zip_url + ".CHECKSUM",
        "expected_sha256": expected,
        "actual_sha256": actual,
        "checksum_validated": True,
        "zip_size_bytes": len(payload),
        "rows": len(rows),
        "status": "VERIFIED",
    }


def _month_starts(start: date, stop_exclusive: date) -> list[date]:
    cursor = date(start.year, start.month, 1)
    result = []
    while cursor < stop_exclusive:
        result.append(cursor)
        cursor = date(
            cursor.year + (cursor.month == 12),
            1 if cursor.month == 12 else cursor.month + 1,
            1,
        )
    return result


def _dates_in_month(month_start: date, last_day: date) -> list[date]:
    result = []
    cursor = month_start
    while cursor <= last_day and cursor.month == month_start.month:
        result.append(cursor)
        cursor += timedelta(days=1)
    return result


def _deduplicate_sort(
    rows: list[list[Any]]
) -> tuple[list[list[Any]], dict[str, Any]]:
    by_open: dict[int, list[Any]] = {}
    duplicates = 0
    conflicts = []
    out_of_order = 0
    previous = None
    for row in rows:
        timestamp = int(row[0])
        if previous is not None and timestamp < previous:
            out_of_order += 1
        previous = timestamp
        existing = by_open.get(timestamp)
        if existing is None:
            by_open[timestamp] = row
        else:
            duplicates += 1
            if existing[1:6] != row[1:6]:
                conflicts.append({
                    "open_time_utc": _iso_ms(timestamp),
                    "first_ohlcv": existing[1:6],
                    "duplicate_ohlcv": row[1:6],
                })
    ordered = [by_open[timestamp] for timestamp in sorted(by_open)]
    return ordered, {
        "duplicate_rows_removed": duplicates,
        "conflicting_duplicate_count": len(conflicts),
        "conflicting_duplicates": conflicts,
        "out_of_order_rows_in_ingestion_sequence": out_of_order,
        "monotonic_after_sort_and_deduplication": all(
            ordered[index][0] < ordered[index + 1][0]
            for index in range(len(ordered) - 1)
        ),
    }


def _gap_report(
    candles: list[list[Any]], interval_ms: int
) -> tuple[list[dict[str, Any]], list[tuple[int, int]]]:
    gaps = []
    boundaries = [0]
    for index in range(1, len(candles)):
        previous = int(candles[index - 1][0])
        current = int(candles[index][0])
        delta = current - previous
        if delta != interval_ms:
            boundaries.append(index)
            gaps.append({
                "previous_candle_open_utc": _iso_ms(previous),
                "next_candle_open_utc": _iso_ms(current),
                "observed_delta_seconds": delta / 1000.0,
                "expected_delta_seconds": interval_ms / 1000.0,
                "estimated_missing_candles": (
                    delta // interval_ms - 1
                    if delta > 0 and delta % interval_ms == 0 else None
                ),
            })
    boundaries.append(len(candles))
    segments = [
        (boundaries[index], boundaries[index + 1])
        for index in range(len(boundaries) - 1)
        if boundaries[index + 1] > boundaries[index]
    ]
    return gaps, segments


def fetch_binance_vision_1d(
    now_utc: datetime | None = None,
) -> tuple[list[list[Any]], dict[str, Any], list[dict[str, Any]]]:
    now_utc = now_utc or datetime.now(timezone.utc)
    current_month = date(now_utc.year, now_utc.month, 1)
    monthly_plan = _month_starts(VISION_START, current_month)
    latest_daily_date = now_utc.date() - timedelta(days=1)
    current_daily_plan = (
        _dates_in_month(current_month, latest_daily_date)
        if latest_daily_date >= current_month else []
    )

    collected: list[list[Any]] = []
    manifest: list[dict[str, Any]] = []
    missing_months: list[str] = []
    fallback_missing_days: list[str] = []
    monthly_verified = 0
    daily_verified = 0
    complete_monthly_fallbacks = 0

    for month in monthly_plan:
        period = f"{month.year:04d}-{month.month:02d}"
        rows, archive_report = fetch_verified_vision_1d_archive("monthly", period)
        manifest.append({
            "source": "binance_vision",
            "symbol": SYMBOL,
            "interval": "1d",
            "kind": "monthly",
            **archive_report,
        })
        if rows is not None:
            collected.extend(rows)
            monthly_verified += 1
        else:
            missing_months.append(period)
            next_month = date(
                month.year + (month.month == 12),
                1 if month.month == 12 else month.month + 1,
                1,
            )
            month_last_day = next_month - timedelta(days=1)
            fallback_rows: list[list[Any]] = []
            missing_this_month = []
            for day in _dates_in_month(month, month_last_day):
                daily_rows, daily_report = fetch_verified_vision_1d_archive(
                    "daily", day.isoformat()
                )
                manifest.append({
                    "source": "binance_vision",
                    "symbol": SYMBOL,
                    "interval": "1d",
                    "kind": "daily_monthly_fallback",
                    **daily_report,
                })
                if daily_rows is None:
                    missing_this_month.append(day.isoformat())
                else:
                    fallback_rows.extend(daily_rows)
                    daily_verified += 1
                time.sleep(0.015)
            if not missing_this_month:
                collected.extend(fallback_rows)
                complete_monthly_fallbacks += 1
            else:
                fallback_missing_days.extend(missing_this_month)

    current_daily_missing = []
    for day in current_daily_plan:
        rows, archive_report = fetch_verified_vision_1d_archive(
            "daily", day.isoformat()
        )
        manifest.append({
            "source": "binance_vision",
            "symbol": SYMBOL,
            "interval": "1d",
            "kind": "daily_current_month",
            **archive_report,
        })
        if rows is None:
            current_daily_missing.append(day.isoformat())
        else:
            collected.extend(rows)
            daily_verified += 1
        time.sleep(0.015)

    ordered, ordering = _deduplicate_sort(collected)
    gaps, segments = _gap_report(ordered, INTERVALS_MS["1d"])
    missing_set = set(current_daily_missing)
    trailing_missing = []
    for day in reversed(current_daily_plan):
        day_text = day.isoformat()
        if day_text in missing_set:
            trailing_missing.append(day_text)
        else:
            break
    trailing_missing.reverse()
    interior_missing = sorted(missing_set - set(trailing_missing))
    archive_coverage_complete = (
        len(missing_months) == complete_monthly_fallbacks
        and not fallback_missing_days
        and not interior_missing
    )
    status = (
        "CONFLICTING_DUPLICATES"
        if ordering["conflicting_duplicate_count"]
        else "INCOMPLETE_ARCHIVE_COVERAGE"
        if not archive_coverage_complete
        else "COMPLETED"
        if ordered else "EMPTY"
    )
    report = {
        "source": "Binance Vision official Spot historical archives",
        "symbol": SYMBOL,
        "interval": "1d",
        "requested_start_utc": "2021-01-01T00:00:00+00:00",
        "downloaded_through_last_available_candle_utc": (
            _iso_ms(int(ordered[-1][0])) if ordered else None
        ),
        "current_month_daily_dates_requested": [
            day.isoformat() for day in current_daily_plan
        ],
        "current_month_trailing_daily_archives_not_yet_available": trailing_missing,
        "current_month_interior_daily_archives_missing": interior_missing,
        "monthly_archives_expected": len(monthly_plan),
        "monthly_archives_sha256_verified": monthly_verified,
        "monthly_archives_rebuilt_from_complete_daily_archives": complete_monthly_fallbacks,
        "monthly_archives_missing": missing_months,
        "daily_archives_sha256_verified": daily_verified,
        "sha256_verified_zip_count": sum(
            1 for item in manifest if item.get("checksum_validated")
        ),
        "missing_archive_entries": sum(
            1 for item in manifest if item.get("status") == "MISSING"
        ),
        "archive_coverage_complete_through_last_published_daily": archive_coverage_complete,
        "candles_before_deduplication": len(collected),
        "candles_after_deduplication": len(ordered),
        **ordering,
        "gap_count": len(gaps),
        "gaps": gaps,
        "continuous_segment_count": len(segments),
        "first_candle_utc": _iso_ms(int(ordered[0][0])) if ordered else None,
        "last_candle_utc": _iso_ms(int(ordered[-1][0])) if ordered else None,
        "timestamp_normalization": {
            "cutover_utc": "2025-01-01T00:00:00+00:00",
            "raw_unit_before_cutover": "13-digit milliseconds",
            "raw_unit_from_cutover": "16-digit microseconds",
            "canonical_unit": "epoch milliseconds",
            "validation_applied_to_every_open_and_close_timestamp": True,
        },
        "policy": {
            "no_imputation": True,
            "forward_fill": False,
            "interpolation": False,
            "synthetic_candles": 0,
            "expected_delta_seconds": 86400,
        },
        "dataset_status": status,
    }
    return ordered, report, manifest


def _build_indicators(candles: list[list[Any]]) -> dict[str, list[Any]]:
    indicators = _indicators(candles)
    closes = [float(row[4]) for row in candles]
    highs = [float(row[2]) for row in candles]
    indicators["ema20"] = _ema(closes, 20)
    donchian = [None] * len(candles)
    for index in range(20, len(candles)):
        donchian[index] = max(highs[index - 20:index])
    indicators["donchian_high_prev20"] = donchian
    return indicators


def generate_signals(
    candles: list[list[Any]], indicators: dict[str, list[Any]]
) -> dict[str, dict[int, dict[str, Any]]]:
    signals = {"TREND_DONCHIAN": {}, "TREND_PULLBACK": {}}
    for index in range(WARMUP_BARS, len(candles) - 1):
        previous = index - 1
        required = (
            indicators["ema20"][previous],
            indicators["ema_50"][previous],
            indicators["ema_50"][index],
            indicators["ema_200"][index],
            indicators["atr"][index],
            indicators["donchian_high_prev20"][index],
        )
        if any(value is None for value in required):
            continue
        close = float(candles[index][4])
        open_price = float(candles[index][1])
        prev_open = float(candles[previous][1])
        prev_close = float(candles[previous][4])
        prev_low = float(candles[previous][3])
        prev_high = float(candles[previous][2])
        ema20_prev = float(indicators["ema20"][previous])
        ema50_prev = float(indicators["ema_50"][previous])
        ema50_now = float(indicators["ema_50"][index])
        ema200_now = float(indicators["ema_200"][index])
        atr = float(indicators["atr"][index])
        if atr <= 0.0:
            continue
        trend_regime = close > ema200_now and ema50_now > ema200_now
        if not trend_regime:
            continue

        donchian_high = float(indicators["donchian_high_prev20"][index])
        if close > donchian_high:
            signals["TREND_DONCHIAN"][index] = {
                "atr": atr,
                "setup": "CLOSE_ABOVE_PREVIOUS_20_CANDLE_HIGH",
                "donchian_high_prev20": donchian_high,
            }

        ema50_rising = ema50_now > ema50_prev
        pullback_zone_touch = (
            prev_low <= ema20_prev * 1.002
            or prev_low <= ema50_prev * 1.002
        )
        previous_candle_receded = prev_close < prev_open
        previous_close_holds_ema50 = prev_close >= ema50_prev
        continuation_confirmed = close > open_price and close > prev_high
        if (
            ema50_rising
            and pullback_zone_touch
            and previous_candle_receded
            and previous_close_holds_ema50
            and continuation_confirmed
        ):
            signals["TREND_PULLBACK"][index] = {
                "atr": atr,
                "setup": "EMA20_OR_EMA50_PULLBACK_WITH_BULLISH_HIGH_BREAK",
                "ema20_prev": ema20_prev,
                "ema50_prev": ema50_prev,
            }
    return signals


def _net_close(close: float, entry_fill: float, quantity: float, entry_fee: float) -> tuple[bool, float]:
    exit_fill = close * (1.0 - SLIPPAGE_PER_SIDE)
    exit_quote = exit_fill * quantity
    net = (
        (exit_fill - entry_fill) * quantity
        - entry_fee
        - exit_quote * FEE_PER_SIDE
    )
    return net > 0.0, net


def _signal_horizon(
    post_entry: list[list[Any]],
    entry_fill: float,
    atr: float,
    stop_distance_atr: float,
    horizon: int,
) -> dict[str, Any] | None:
    if len(post_entry) < horizon:
        return None
    window = post_entry[:horizon]
    quantity = NOTIONAL_USD / entry_fill
    entry_fee = NOTIONAL_USD * FEE_PER_SIDE
    lows = [float(row[3]) for row in window]
    highs = [float(row[2]) for row in window]
    positive_at = None
    stop_at = None
    negative_gross_first = float(window[0][4]) < entry_fill
    net_pnls = []
    for offset, candle in enumerate(window, start=1):
        positive, net = _net_close(
            float(candle[4]), entry_fill, quantity, entry_fee
        )
        net_pnls.append(net)
        if positive and positive_at is None:
            positive_at = offset
        if float(candle[3]) <= entry_fill - stop_distance_atr * atr and stop_at is None:
            stop_at = offset
    recovery = (
        positive_at
        if positive_at is not None and (stop_at is None or positive_at < stop_at)
        else None
    )
    mae_before_recovery = (
        max(0.0, (entry_fill - min(lows[:recovery])) / atr)
        if recovery is not None else None
    )
    events = []
    if stop_at is not None:
        events.append((stop_at, 0, "INITIAL_STOP"))
    if recovery is not None:
        events.append((recovery, 1, "NET_POSITIVE_CLOSE"))
    first_event = min(events) if events else None
    return {
        "mae_atr": max(0.0, (entry_fill - min(lows)) / atr),
        "mfe_atr": max(0.0, (max(highs) - entry_fill) / atr),
        "first_candle_close_negative_gross": negative_gross_first,
        "first_candle_close_negative_net": net_pnls[0] <= 0.0,
        "recovered_net_positive_before_initial_stop": recovery is not None,
        "first_net_positive_close_candles": recovery,
        "first_initial_stop_touch_candles": stop_at,
        "mae_before_net_recovery_atr": mae_before_recovery,
        "first_event": first_event[2] if first_event else "NONE_WITHIN_HORIZON",
    }


def _mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def _median(values: list[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / 2.0


def _aggregate_horizon(rows: list[dict[str, Any]], horizon: int) -> dict[str, Any]:
    items = [row[f"h{horizon}"] for row in rows if row.get(f"h{horizon}") is not None]
    count = len(items)
    recoveries = [item for item in items if item["recovered_net_positive_before_initial_stop"]]
    recovery_mae = [
        float(item["mae_before_net_recovery_atr"])
        for item in items if item["mae_before_net_recovery_atr"] is not None
    ]
    return {
        "complete_windows": count,
        "truncated_windows": len(rows) - count,
        "mae_atr_mean": _mean([float(item["mae_atr"]) for item in items]),
        "mae_atr_median": _median([float(item["mae_atr"]) for item in items]),
        "mfe_atr_mean": _mean([float(item["mfe_atr"]) for item in items]),
        "mfe_atr_median": _median([float(item["mfe_atr"]) for item in items]),
        "pct_first_candle_close_negative_gross": (
            sum(bool(item["first_candle_close_negative_gross"]) for item in items) / count * 100.0
            if count else None
        ),
        "pct_first_candle_close_negative_net": (
            sum(bool(item["first_candle_close_negative_net"]) for item in items) / count * 100.0
            if count else None
        ),
        "recovery_count": len(recoveries),
        "pct_recovered_before_initial_stop": (
            len(recoveries) / count * 100.0 if count else None
        ),
        "mae_before_recovery_atr_mean": _mean(recovery_mae),
        "time_to_net_positive_close_mean": _mean([
            float(item["first_net_positive_close_candles"])
            for item in items if item["first_net_positive_close_candles"] is not None
        ]),
        "time_to_initial_stop_mean": _mean([
            float(item["first_initial_stop_touch_candles"])
            for item in items if item["first_initial_stop_touch_candles"] is not None
        ]),
        "first_event_counts": dict(Counter(item["first_event"] for item in items)),
    }


def _close_trade(
    position: dict[str, Any], exit_reference: float, reason: str,
    exit_index: int, candles: list[list[Any]],
) -> dict[str, Any]:
    exit_fill = exit_reference * (1.0 - SLIPPAGE_PER_SIDE)
    quantity = float(position["quantity"])
    exit_quote = exit_fill * quantity
    gross = (exit_fill - float(position["entry_fill"])) * quantity
    fees = float(position["entry_fee"]) + exit_quote * FEE_PER_SIDE
    net = gross - fees
    return {
        "variant": position["variant"],
        "signal_time_utc": _iso_ms(int(candles[int(position["signal_index"])][0])),
        "entry_time_utc": _iso_ms(int(candles[int(position["entry_index"])][0])),
        "exit_time_utc": _iso_ms(int(candles[exit_index][0])),
        "entry_fill_with_slippage": float(position["entry_fill"]),
        "exit_reference_price": exit_reference,
        "exit_fill_after_slippage": exit_fill,
        "signal_atr": float(position["atr"]),
        "initial_stop": float(position["initial_stop"]),
        "target": position["target"],
        "quantity_btc": quantity,
        "gross_pnl_usd": gross,
        "fees_usd": fees,
        "net_pnl_usd": net,
        "return_pct_on_fixed_notional": net / NOTIONAL_USD * 100.0,
        "bars_held": exit_index - int(position["entry_index"]) + 1,
        "exit_reason": reason,
    }


def _open_position(
    variant: str, signal_index: int, entry_index: int,
    signal: dict[str, Any], entry_open: float,
) -> dict[str, Any]:
    atr = float(signal["atr"])
    entry_fill = entry_open * (1.0 + SLIPPAGE_PER_SIDE)
    stop_multiple = float(VARIANTS[variant]["stop_atr"])
    target_multiple = VARIANTS[variant]["target_atr"]
    return {
        "variant": variant,
        "signal_index": signal_index,
        "entry_index": entry_index,
        "entry_fill": entry_fill,
        "quantity": NOTIONAL_USD / entry_fill,
        "entry_fee": NOTIONAL_USD * FEE_PER_SIDE,
        "atr": atr,
        "initial_stop": entry_fill - stop_multiple * atr,
        "active_stop": entry_fill - stop_multiple * atr,
        "target": (
            entry_fill + float(target_multiple) * atr
            if target_multiple is not None else None
        ),
        "highest_high": entry_fill,
    }


def _backtest_period_segment(
    candles: list[list[Any]],
    signals: dict[str, dict[int, dict[str, Any]]],
    variant: str,
    local_start: int,
    local_end: int,
) -> list[dict[str, Any]]:
    variant_signals = signals[variant]
    trades = []
    position = None
    pending_entry = None
    for index in range(local_start, local_end):
        candle = candles[index]
        open_price, high, low, close = map(
            float, (candle[1], candle[2], candle[3], candle[4])
        )

        if pending_entry is not None:
            signal_index, signal = pending_entry
            position = _open_position(
                variant, signal_index, index, signal, open_price
            )
            pending_entry = None

        if position is not None:
            active_stop = float(position["active_stop"])
            target = position["target"]
            exit_reference = None
            exit_reason = None

            if open_price <= active_stop:
                exit_reference, exit_reason = open_price, "STOP_GAP"
            elif target is not None and open_price >= float(target):
                # Conservative target fill at the limit price, not the better opening price.
                exit_reference, exit_reason = float(target), "TARGET_GAP"
            else:
                stop_hit = low <= active_stop
                target_hit = target is not None and high >= float(target)
                if stop_hit and target_hit:
                    exit_reference, exit_reason = active_stop, "STOP_FIRST_SAME_CANDLE"
                elif stop_hit:
                    exit_reference, exit_reason = active_stop, "STOP_TOUCH"
                elif target_hit:
                    exit_reference, exit_reason = float(target), "TARGET_TOUCH"

            if exit_reference is not None:
                trades.append(_close_trade(
                    position, float(exit_reference), str(exit_reason), index, candles
                ))
                position = None
            elif variant == "TREND_DONCHIAN":
                # The just-closed candle updates the high-water mark. Its new
                # trail is active only from the next candle (no look-ahead).
                position["highest_high"] = max(float(position["highest_high"]), high)
                trail = (
                    float(position["highest_high"])
                    - 2.5 * float(position["atr"])
                )
                position["active_stop"] = max(
                    float(position["initial_stop"]), trail
                )

        # Signal is only known at this completed candle close; entry is next open.
        if (
            position is None
            and pending_entry is None
            and index in variant_signals
            and index + 1 < local_end
        ):
            pending_entry = (index, variant_signals[index])

    # No position may cross a data gap or WF/Holdout boundary.
    if position is not None:
        final_index = local_end - 1
        trades.append(_close_trade(
            position, float(candles[final_index][4]),
            "PERIOD_OR_SEGMENT_END_LIQUIDATION", final_index, candles
        ))
    return trades


def _trade_metrics(trades: list[dict[str, Any]]) -> dict[str, Any]:
    pnl = [float(trade["net_pnl_usd"]) for trade in trades]
    wins = [value for value in pnl if value > 0]
    losses = [value for value in pnl if value < 0]
    gross_profit = sum(wins)
    gross_loss = abs(sum(losses))
    equity = INITIAL_EQUITY_USD
    peak = INITIAL_EQUITY_USD
    max_drawdown = 0.0
    max_drawdown_peak_pct = 0.0
    for value in pnl:
        equity += value
        peak = max(peak, equity)
        drawdown = peak - equity
        max_drawdown = max(max_drawdown, drawdown)
        if peak > 0:
            max_drawdown_peak_pct = max(max_drawdown_peak_pct, drawdown / peak * 100.0)
    profit_factor = gross_profit / gross_loss if gross_loss > 0 else None
    return {
        "completed_trade_count": len(trades),
        "net_profit_usd": sum(pnl),
        "gross_profit_usd": gross_profit,
        "gross_loss_usd": gross_loss,
        "profit_factor": profit_factor,
        "profit_factor_unbounded_no_losses": bool(gross_profit > 0 and gross_loss == 0),
        "win_rate_pct": len(wins) / len(trades) * 100.0 if trades else None,
        "net_expectancy_usd_per_trade": _mean(pnl),
        "max_drawdown_usd": max_drawdown,
        "max_drawdown_pct_of_peak_equity": max_drawdown_peak_pct,
        "max_drawdown_pct_of_initial_reference_capital": (
            max_drawdown / INITIAL_EQUITY_USD * 100.0
        ),
        "ending_equity_usd": equity,
        "mean_bars_held": _mean([float(trade["bars_held"]) for trade in trades]),
        "period_end_liquidation_count": sum(
            trade["exit_reason"] == "PERIOD_OR_SEGMENT_END_LIQUIDATION"
            for trade in trades
        ),
    }


def _windows(eligible_candles: int) -> list[dict[str, Any]]:
    development_end = int(eligible_candles * 0.8)
    boundaries = [
        int(round(index * development_end / 5.0))
        for index in range(6)
    ]
    result = [
        {
            "name": f"WF_{index + 1}",
            "start_index": boundaries[index],
            "end_index": boundaries[index + 1],
            "role": "WALK_FORWARD",
        }
        for index in range(5)
    ]
    result.append({
        "name": "HOLDOUT_20",
        "start_index": development_end,
        "end_index": eligible_candles,
        "role": "INDEPENDENT_FINAL_HOLDOUT",
    })
    return result


def _flatten_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not rows:
        path.write_text("no_rows\n", encoding="utf-8")
        return
    flattened = []
    for row in rows:
        item = {}
        for key, value in row.items():
            if isinstance(value, dict):
                for subkey, subvalue in value.items():
                    item[f"{key}_{subkey}"] = (
                        json.dumps(subvalue, separators=(",", ":"))
                        if isinstance(subvalue, (list, dict)) else subvalue
                    )
            else:
                item[key] = value
        flattened.append(item)
    fields = sorted({key for row in flattened for key in row})
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(flattened)


def audit_dataset(
    candles: list[list[Any]],
    interval: str,
    dataset_key: str,
    integrity: dict[str, Any],
    out_dir: Path,
) -> dict[str, Any]:
    interval_ms = INTERVALS_MS[interval]
    gaps, segments = _gap_report(candles, interval_ms)
    prepared = []
    warmup_discarded = 0
    short_segment_reports = []
    eligible_cursor = 0
    eligible_bars_by_segment = []

    for segment_number, (start, end) in enumerate(segments, start=1):
        segment = candles[start:end]
        if len(segment) <= WARMUP_BARS:
            warmup_discarded += len(segment)
            short_segment_reports.append({
                "segment": segment_number,
                "candles": len(segment),
                "status": "DISCARDED_ENTIRE_SEGMENT_BELOW_1000_CANDLE_WARMUP",
                "start_utc": _iso_ms(int(segment[0][0])),
                "end_utc": _iso_ms(int(segment[-1][0])),
            })
            prepared.append({
                "segment_number": segment_number,
                "source_start": start,
                "source_end": end,
                "candles": segment,
                "indicators": None,
                "signals": None,
                "eligible_global_start": None,
                "eligible_count": 0,
            })
            eligible_bars_by_segment.append(0)
            continue

        indicators = _build_indicators(segment)
        signals = generate_signals(segment, indicators)
        eligible_count = len(segment) - WARMUP_BARS
        warmup_discarded += WARMUP_BARS
        prepared.append({
            "segment_number": segment_number,
            "source_start": start,
            "source_end": end,
            "candles": segment,
            "indicators": indicators,
            "signals": signals,
            "eligible_global_start": eligible_cursor,
            "eligible_count": eligible_count,
        })
        eligible_bars_by_segment.append(eligible_count)
        eligible_cursor += eligible_count

    eligible_total = eligible_cursor
    windows = _windows(eligible_total)
    scorecards: dict[str, Any] = {name: {} for name in VARIANTS}
    scorecard_rows = []
    trade_rows = []
    telemetry_rows = []
    signal_counts_by_period: dict[str, Any] = {}
    telemetry_by_period: dict[str, Any] = {}

    for window in windows:
        window_start = int(window["start_index"])
        window_end = int(window["end_index"])
        trades_by_variant = {name: [] for name in VARIANTS}
        telemetry_by_variant = {name: [] for name in VARIANTS}
        signal_counts = {name: 0 for name in VARIANTS}

        for item in prepared:
            if item["indicators"] is None or not item["eligible_count"]:
                continue
            segment_global_start = int(item["eligible_global_start"])
            segment_global_end = segment_global_start + int(item["eligible_count"])
            intersection_start = max(window_start, segment_global_start)
            intersection_end = min(window_end, segment_global_end)
            if intersection_end <= intersection_start:
                continue

            local_start = WARMUP_BARS + (intersection_start - segment_global_start)
            local_end = WARMUP_BARS + (intersection_end - segment_global_start)
            segment = item["candles"]
            signals = item["signals"]

            for variant in VARIANTS:
                variant_signals = signals[variant]
                period_signal_rows = telemetry_by_variant[variant]
                for signal_index, signal in variant_signals.items():
                    if not (local_start <= signal_index < local_end - 1):
                        continue
                    entry_index = signal_index + 1
                    entry_fill = float(segment[entry_index][1]) * (1.0 + SLIPPAGE_PER_SIDE)
                    atr = float(signal["atr"])
                    row = {
                        "dataset": dataset_key,
                        "interval": interval,
                        "period": window["name"],
                        "variant": variant,
                        "signal_time_utc": _iso_ms(int(segment[signal_index][0])),
                        "entry_time_utc": _iso_ms(int(segment[entry_index][0])),
                        "entry_fill": entry_fill,
                        "signal_atr": atr,
                        "setup": signal.get("setup"),
                    }
                    post = segment[entry_index:local_end]
                    for horizon in HORIZONS:
                        row[f"h{horizon}"] = _signal_horizon(
                            post,
                            entry_fill,
                            atr,
                            float(VARIANTS[variant]["stop_atr"]),
                            horizon,
                        )
                    period_signal_rows.append(row)
                    telemetry_rows.append(row)
                    signal_counts[variant] += 1

                variant_trades = _backtest_period_segment(
                    segment, signals, variant, local_start, local_end
                )
                for trade in variant_trades:
                    trade.update({
                        "dataset": dataset_key,
                        "interval": interval,
                        "period": window["name"],
                        "segment": item["segment_number"],
                    })
                trades_by_variant[variant].extend(variant_trades)
                trade_rows.extend(variant_trades)

        signal_counts_by_period[window["name"]] = signal_counts
        telemetry_by_period[window["name"]] = {
            variant: {
                "signal_count": len(telemetry_by_variant[variant]),
                "horizons": {
                    str(horizon): _aggregate_horizon(
                        telemetry_by_variant[variant], horizon
                    )
                    for horizon in HORIZONS
                },
            }
            for variant in VARIANTS
        }

        for variant, trades in trades_by_variant.items():
            metrics = _trade_metrics(trades)
            sample_ok = metrics["completed_trade_count"] >= MIN_TRADES_PER_PERIOD
            pf_ok = (
                metrics["profit_factor_unbounded_no_losses"]
                or (
                    metrics["profit_factor"] is not None
                    and metrics["profit_factor"] > PF_THRESHOLD
                )
            )
            expectancy_ok = (
                metrics["net_expectancy_usd_per_trade"] is not None
                and metrics["net_expectancy_usd_per_trade"] > 0.0
            )
            drawdown_ok = (
                metrics["max_drawdown_pct_of_initial_reference_capital"]
                <= MAX_DRAWDOWN_INITIAL_CAPITAL_PCT
            )
            row = {
                "dataset": dataset_key,
                "interval": interval,
                "period": window["name"],
                "variant": variant,
                **metrics,
                "sample_gate": "PASS" if sample_ok else "INSUFFICIENT_SAMPLE",
                "profit_factor_gate": pf_ok,
                "expectancy_gate": expectancy_ok,
                "drawdown_gate": drawdown_ok,
            }
            scorecard_rows.append(row)
            scorecards[variant][window["name"]] = row

    variant_statuses = {}
    for variant in VARIANTS:
        period_items = [scorecards[variant][period] for period in PERIOD_NAMES]
        if integrity.get("dataset_status") != "COMPLETED":
            status = "DATA_INTEGRITY_REVIEW"
        elif any(row["sample_gate"] == "INSUFFICIENT_SAMPLE" for row in period_items):
            status = "INSUFFICIENT_SAMPLE"
        elif not all(
            row["profit_factor_gate"]
            and row["expectancy_gate"]
            and row["drawdown_gate"]
            for row in period_items
        ):
            status = "REJECTED"
        else:
            status = "APPROVED"
        variant_statuses[variant] = {
            "status": status,
            "promotion_approved": status == "APPROVED",
            "all_six_periods_passed": status == "APPROVED",
            "periods": scorecards[variant],
        }

    telemetry_overall = {
        variant: {
            "signal_count": sum(
                telemetry_by_period[period][variant]["signal_count"]
                for period in PERIOD_NAMES
            ),
            "horizons": {
                str(horizon): _aggregate_horizon(
                    [
                        row for row in telemetry_rows
                        if row["variant"] == variant
                    ],
                    horizon,
                )
                for horizon in HORIZONS
            },
        }
        for variant in VARIANTS
    }

    report = {
        "delivery": "PR #77 — TREND_DONCHIAN and TREND_PULLBACK, 4h primary + 1D secondary",
        "dataset": dataset_key,
        "interval": interval,
        "dataset_status": integrity.get("dataset_status"),
        "candle_count": len(candles),
        "data_integrity": integrity,
        "warmup_and_segments": {
            "required_continuous_candles": WARMUP_BARS,
            "warmup_candles_discarded": warmup_discarded,
            "continuous_segments_total": len(segments),
            "gaps_reported": len(gaps),
            "segments_discarded_entirely_below_warmup": len(short_segment_reports),
            "discarded_segment_details": short_segment_reports,
            "eligible_candles_by_segment": eligible_bars_by_segment,
            "total_eligible_candles_after_warmup": eligible_total,
            "indicators_reinitialized_after_each_gap": True,
            "trade_state_carried_across_gaps": False,
        },
        "split": {
            "method": "Warmup is removed separately from each continuous segment first; the remaining eligible candles are concatenated chronologically as observations (without adding candles), first 80% is split into five equal consecutive WF periods, final 20% is independent holdout.",
            "walk_forward_periods": windows[:5],
            "independent_holdout": windows[5],
            "positions_carried_across_period_boundaries": False,
            "period_end_positions_liquidated_at_last_close_with_costs": True,
        },
        "strategy_definitions": {
            "TREND_DONCHIAN": {
                "regime": "Completed signal close > EMA200 AND EMA50 > EMA200.",
                "entry": "Completed signal close > maximum high of the previous 20 completed candles (signal candle excluded). Entry is next candle open +5 bps.",
                "initial_stop": "Entry fill - 2.0 x ATR14 measured on the signal candle.",
                "trailing_stop": "max(initial_stop, highest high observed through the prior completed candle - 2.5 x ATR frozen at entry); high-water mark updated at close and new stop applies only to next candle.",
                "fixed_target": "NONE",
                "breakeven": "DISABLED",
            },
            "TREND_PULLBACK": {
                "regime": "Completed signal close > EMA200 AND EMA50 > EMA200 AND current EMA50 > previous EMA50.",
                "pullback": "Previous candle must be bearish (previous close < previous open), previous low <= previous EMA20 x 1.002 OR previous EMA50 x 1.002, and previous close >= previous EMA50.",
                "confirmation": "Current completed candle close > current open AND current close > previous candle high.",
                "entry": "Next candle open +5 bps.",
                "stop": "Entry fill - 1.5 x ATR14 measured on the signal candle.",
                "target": "Entry fill + 3.0 x ATR14 measured on the signal candle.",
                "breakeven": "DISABLED",
            },
        },
        "execution_costs_and_risk": {
            "long_only": True,
            "one_position_per_variant_per_period_and_continuous_segment": True,
            "entry": "Next candle open x (1 + 0.0005).",
            "exit": "Exit reference price x (1 - 0.0005).",
            "commission_per_side": FEE_PER_SIDE,
            "slippage_per_side": SLIPPAGE_PER_SIDE,
            "round_trip_cost_bps_at_flat_price": ROUND_TRIP_BPS,
            "fixed_notional_usd": NOTIONAL_USD,
            "initial_reference_capital_usd": INITIAL_EQUITY_USD,
            "same_candle_stop_target_ambiguity": "STOP_FIRST",
            "target_gap_fill": "Conservative fill at target price, not the better opening price.",
            "stop_gap_fill": "At the worse next opening price.",
            "positions_across_data_gaps_or_periods": "FORBIDDEN",
        },
        "approval_rule": {
            "completed_trades_each_of_five_wf_and_holdout_minimum": MIN_TRADES_PER_PERIOD,
            "profit_factor_strictly_greater_than": PF_THRESHOLD,
            "net_expectancy_strictly_positive": True,
            "max_drawdown_pct_of_initial_reference_capital_at_most": MAX_DRAWDOWN_INITIAL_CAPITAL_PCT,
            "all_six_periods_required": True,
            "status_rule": "Any period below 20 completed trades => INSUFFICIENT_SAMPLE; otherwise all six periods must pass PF, net expectancy and drawdown gates.",
        },
        "signal_counts_by_period": signal_counts_by_period,
        "mae_mfe_by_period": telemetry_by_period,
        "mae_mfe_overall_by_variant": telemetry_overall,
        "variant_results": variant_statuses,
        "artifacts": {
            "scorecard_csv": f"{dataset_key}_scorecard.csv",
            "trades_csv": f"{dataset_key}_trades.csv",
            "mae_mfe_csv": f"{dataset_key}_mae_mfe.csv",
        },
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    _flatten_csv(out_dir / report["artifacts"]["scorecard_csv"], scorecard_rows)
    _flatten_csv(out_dir / report["artifacts"]["trades_csv"], trade_rows)
    _flatten_csv(out_dir / report["artifacts"]["mae_mfe_csv"], telemetry_rows)
    return report


def run_delivery(out_dir: Path, now_utc: datetime | None = None) -> dict[str, Any]:
    now_utc = now_utc or datetime.now(timezone.utc)
    out_dir.mkdir(parents=True, exist_ok=True)
    report: dict[str, Any] = {
        "generated_at_utc": now_utc.isoformat(),
        "delivery": "PR #77 — 4h primary TREND_DONCHIAN vs TREND_PULLBACK; independent 1D secondary validation",
        "governance": {
            "research_only": True,
            "live_trader_modified": False,
            "live_trading_authorized": False,
            "real_money_blocked": True,
            "orders_submitted": False,
            "live_trader_expected_sha": "19adc846b687c7ebf9c2d720ae899e98ff9eec29",
            "no_intraday_mean_reversion_sensitivity": True,
            "known_1h_holdout_from_pr75_excluded": True,
            "pr76_30m_holdout_not_reused": True,
            "forward_test_required_before_any_live_consideration": True,
        },
        "datasets": {},
        "archive_manifests": {},
    }
    all_integrity_complete = True

    try:
        candles_4h, integrity_4h, manifest_4h = fetch_binance_vision_dataset(
            "4h", now_utc
        )
        result_4h = audit_dataset(
            candles_4h,
            "4h",
            "binance_vision_BTCUSDT_4h",
            integrity_4h,
            out_dir,
        )
        report["datasets"]["binance_vision_BTCUSDT_4h"] = result_4h
        report["archive_manifests"]["4h"] = "pr77_vision_4h_archive_manifest.csv"
        _flatten_csv(out_dir / report["archive_manifests"]["4h"], manifest_4h)
        all_integrity_complete = all_integrity_complete and integrity_4h.get("dataset_status") == "COMPLETED"
    except Exception as exc:
        report["datasets"]["binance_vision_BTCUSDT_4h"] = {
            "dataset_status": "FETCH_OR_ANALYSIS_FAILED",
            "error": f"{type(exc).__name__}: {exc}",
            "variant_results": {},
        }
        all_integrity_complete = False

    try:
        candles_1d, integrity_1d, manifest_1d = fetch_binance_vision_1d(now_utc)
        result_1d = audit_dataset(
            candles_1d,
            "1d",
            "binance_vision_BTCUSDT_1d",
            integrity_1d,
            out_dir,
        )
        report["datasets"]["binance_vision_BTCUSDT_1d"] = result_1d
        report["archive_manifests"]["1d"] = "pr77_vision_1d_archive_manifest.csv"
        _flatten_csv(out_dir / report["archive_manifests"]["1d"], manifest_1d)
        all_integrity_complete = all_integrity_complete and integrity_1d.get("dataset_status") == "COMPLETED"
    except Exception as exc:
        report["datasets"]["binance_vision_BTCUSDT_1d"] = {
            "dataset_status": "FETCH_OR_ANALYSIS_FAILED",
            "error": f"{type(exc).__name__}: {exc}",
            "variant_results": {},
        }
        all_integrity_complete = False

    report["overall_data_status"] = (
        "COMPLETED" if all_integrity_complete
        else "PARTIAL_OR_FAILED_REQUIRES_REVIEW"
    )
    report["summary"] = {
        dataset: {
            "dataset_status": item.get("dataset_status"),
            "candles": item.get("candle_count"),
            "gaps": item.get("data_integrity", {}).get("gap_count"),
            "segments": item.get("warmup_and_segments", {}).get("continuous_segments_total"),
            "warmup_discarded": item.get("warmup_and_segments", {}).get("warmup_candles_discarded"),
            "eligible_candles": item.get("warmup_and_segments", {}).get("total_eligible_candles_after_warmup"),
            "variants": {
                variant: {
                    "status": variant_result.get("status"),
                    "trades_by_period": {
                        period: metrics.get("completed_trade_count")
                        for period, metrics in variant_result.get("periods", {}).items()
                    },
                }
                for variant, variant_result in item.get("variant_results", {}).items()
            },
        }
        for dataset, item in report["datasets"].items()
    }
    (out_dir / "pr77-delivery-summary.json").write_text(
        json.dumps(report, indent=2, allow_nan=False),
        encoding="utf-8",
    )
    return report


def main() -> None:
    parser = argparse.ArgumentParser(
        description="PR #77 — frozen 4h trend and independent 1D validation research."
    )
    parser.add_argument("--out", default="pr77-audit-artifacts")
    args = parser.parse_args()
    report = run_delivery(Path(args.out))
    print(json.dumps({
        "overall_data_status": report["overall_data_status"],
        "summary": report["summary"],
        "report": str(Path(args.out) / "pr77-delivery-summary.json"),
    }, indent=2))
    if report["overall_data_status"] != "COMPLETED":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
