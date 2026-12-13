"""PR #76: frozen MEAN_REV_A1_30M research on verified isolated Spot datasets.

Research-only: no import/call of live_trader, no private keys, no order execution.
Primary: Binance Vision BTCUSDT 30m from 2021-01-01. Secondary: Binance.US BTCUSD 30m
over 662 days. No data imputation. Every continuous segment loses its first 1,000
candles to indicator warm-up before a signal can be evaluated.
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
from pr75_guarded_mae_mfe import normalize_spot_timestamp, _parse_checksum

VISION_BASE = "https://data.binance.vision/data"
BINANCE_US_BASE = "https://api.binance.us"
SYMBOL_VISION = "BTCUSDT"
SYMBOL_US = "BTCUSD"
INTERVAL = "30m"
INTERVAL_MS = 1_800_000
VISION_START = date(2021, 1, 1)
BINANCE_US_LOOKBACK_DAYS = 662
WARMUP_BARS = 1_000
FEE_PER_SIDE = 0.0002
SLIPPAGE_PER_SIDE = 0.0005
ROUND_TRIP_BPS = 14.0
FIXED_NOTIONAL_USD = 19.0
INITIAL_EQUITY_USD = 20.0
STOP_ATR = 1.2
HORIZONS = (1, 3, 6, 12)
MIN_TRADES_PER_PERIOD = 20
PF_THRESHOLD = 1.25
MAX_DRAWDOWN_PCT_REFERENCE_CAPITAL = 25.0
PERIOD_NAMES = ("WF_1", "WF_2", "WF_3", "WF_4", "WF_5", "HOLDOUT_20")


class DataIntegrityError(RuntimeError):
    pass


def _iso_ms(value: int) -> str:
    return datetime.fromtimestamp(value / 1000.0, tz=timezone.utc).isoformat()


def _request_bytes(url: str, *, missing_ok: bool = False, timeout: int = 60) -> bytes | None:
    response = requests.get(url, timeout=timeout)
    if response.status_code == 404 and missing_ok:
        return None
    response.raise_for_status()
    return response.content


def _parse_vision_zip(payload: bytes) -> list[list[Any]]:
    rows: list[list[Any]] = []
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        csv_names = [name for name in archive.namelist() if name.lower().endswith(".csv")]
        if len(csv_names) != 1:
            raise DataIntegrityError(f"Esperado exatamente um CSV no ZIP; encontrados {csv_names}.")
        with archive.open(csv_names[0]) as stream:
            reader = csv.reader(io.TextIOWrapper(stream, encoding="utf-8-sig", newline=""))
            for line_number, fields in enumerate(reader, start=1):
                if not fields:
                    continue
                if line_number == 1 and not fields[0].strip().lstrip("-").isdigit():
                    continue
                if len(fields) != 12:
                    raise DataIntegrityError(
                        f"{csv_names[0]} linha {line_number}: esperadas 12 colunas, recebidas {len(fields)}."
                    )
                open_ms = normalize_spot_timestamp(fields[0], "open_time")
                close_ms = normalize_spot_timestamp(fields[6], "close_time")
                if close_ms < open_ms or close_ms - open_ms > INTERVAL_MS:
                    raise DataIntegrityError(f"Intervalo open/close inválido em {csv_names[0]} linha {line_number}.")
                row = [
                    open_ms, float(fields[1]), float(fields[2]), float(fields[3]),
                    float(fields[4]), float(fields[5]),
                ]
                if not all(math.isfinite(float(value)) for value in row[1:]):
                    raise DataIntegrityError(f"Valor OHLCV não finito em {csv_names[0]} linha {line_number}.")
                if row[2] < max(row[1], row[4]) or row[3] > min(row[1], row[4]) or row[2] < row[3] or row[5] < 0:
                    raise DataIntegrityError(f"OHLCV inválido em {csv_names[0]} linha {line_number}.")
                rows.append(row)
    return rows


def fetch_verified_vision_archive(
    archive_kind: str, period: str
) -> tuple[list[list[Any]] | None, dict[str, Any]]:
    if archive_kind not in ("monthly", "daily"):
        raise ValueError("archive_kind precisa ser monthly ou daily")
    stem = f"{SYMBOL_VISION}-{INTERVAL}-{period}"
    relative = f"spot/{archive_kind}/klines/{SYMBOL_VISION}/{INTERVAL}/{stem}.zip"
    zip_url = f"{VISION_BASE}/{relative}"
    zip_payload = _request_bytes(zip_url, missing_ok=True)
    if zip_payload is None:
        return None, {"archive": relative, "status": "MISSING", "checksum_validated": False}
    checksum_payload = _request_bytes(zip_url + ".CHECKSUM")
    expected = _parse_checksum(checksum_payload or b"", stem + ".zip")
    actual = hashlib.sha256(zip_payload).hexdigest()
    if actual != expected:
        raise DataIntegrityError(
            f"SHA-256 divergente em {stem}.zip: esperado {expected}, recebido {actual}."
        )
    rows = _parse_vision_zip(zip_payload)
    return rows, {
        "archive": relative + ".zip",
        "checksum_url": zip_url + ".CHECKSUM",
        "expected_sha256": expected,
        "actual_sha256": actual,
        "checksum_validated": True,
        "zip_size_bytes": len(zip_payload),
        "rows": len(rows),
        "status": "VERIFIED",
    }


def _month_starts(start: date, stop_exclusive: date) -> list[date]:
    cursor = date(start.year, start.month, 1)
    result = []
    while cursor < stop_exclusive:
        result.append(cursor)
        cursor = date(cursor.year + (cursor.month == 12), 1 if cursor.month == 12 else cursor.month + 1, 1)
    return result


def _dates_in_month(month_start: date, last_day: date) -> list[date]:
    result = []
    cursor = month_start
    while cursor <= last_day and cursor.month == month_start.month:
        result.append(cursor)
        cursor += timedelta(days=1)
    return result


def _deduplicate_sort(rows: list[list[Any]]) -> tuple[list[list[Any]], dict[str, Any]]:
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
        old = by_open.get(timestamp)
        if old is None:
            by_open[timestamp] = row
        else:
            duplicates += 1
            if old[1:6] != row[1:6]:
                conflicts.append({"open_time_utc": _iso_ms(timestamp), "first": old[1:6], "duplicate": row[1:6]})
    ordered = [by_open[timestamp] for timestamp in sorted(by_open)]
    return ordered, {
        "duplicate_rows_removed": duplicates,
        "conflicting_duplicate_count": len(conflicts),
        "conflicting_duplicates": conflicts,
        "out_of_order_rows_in_ingestion_sequence": out_of_order,
        "monotonic_after_sort_and_deduplication": all(
            ordered[i][0] < ordered[i + 1][0] for i in range(len(ordered) - 1)
        ),
    }


def _gap_report(candles: list[list[Any]]) -> tuple[list[dict[str, Any]], list[tuple[int, int]]]:
    gaps = []
    boundaries = [0]
    for index in range(1, len(candles)):
        previous = int(candles[index - 1][0])
        current = int(candles[index][0])
        delta = current - previous
        if delta != INTERVAL_MS:
            boundaries.append(index)
            gaps.append({
                "previous_candle_open_utc": _iso_ms(previous),
                "next_candle_open_utc": _iso_ms(current),
                "observed_delta_seconds": delta / 1000,
                "expected_delta_seconds": INTERVAL_MS / 1000,
                "estimated_missing_candles": delta // INTERVAL_MS - 1 if delta > 0 and delta % INTERVAL_MS == 0 else None,
            })
    boundaries.append(len(candles))
    segments = [(boundaries[i], boundaries[i + 1]) for i in range(len(boundaries) - 1) if boundaries[i + 1] > boundaries[i]]
    return gaps, segments


def fetch_binance_vision_30m(now_utc: datetime | None = None) -> tuple[list[list[Any]], dict[str, Any], list[dict[str, Any]]]:
    now_utc = now_utc or datetime.now(timezone.utc)
    current_month = date(now_utc.year, now_utc.month, 1)
    months = _month_starts(VISION_START, current_month)
    last_daily_date = now_utc.date() - timedelta(days=1)
    current_days = _dates_in_month(current_month, last_daily_date) if last_daily_date >= current_month else []
    collected: list[list[Any]] = []
    manifest: list[dict[str, Any]] = []
    missing_months = []
    fallback_missing_days = []
    monthly_verified = 0
    daily_verified = 0
    monthly_fallback_complete = 0

    for month in months:
        period = f"{month.year:04d}-{month.month:02d}"
        rows, item = fetch_verified_vision_archive("monthly", period)
        manifest.append({"source": "binance_vision", "interval": INTERVAL, "kind": "monthly", **item})
        if rows is not None:
            collected.extend(rows)
            monthly_verified += 1
        else:
            missing_months.append(period)
            next_month = date(month.year + (month.month == 12), 1 if month.month == 12 else month.month + 1, 1)
            month_last = next_month - timedelta(days=1)
            fallback_rows = []
            missing_for_month = []
            for day in _dates_in_month(month, month_last):
                day_rows, day_item = fetch_verified_vision_archive("daily", day.isoformat())
                manifest.append({"source": "binance_vision", "interval": INTERVAL, "kind": "daily_monthly_fallback", **day_item})
                if day_rows is None:
                    missing_for_month.append(day.isoformat())
                else:
                    fallback_rows.extend(day_rows)
                    daily_verified += 1
                time.sleep(0.02)
            if not missing_for_month:
                collected.extend(fallback_rows)
                monthly_fallback_complete += 1
            else:
                fallback_missing_days.extend(missing_for_month)

    current_daily_missing = []
    for day in current_days:
        day_rows, day_item = fetch_verified_vision_archive("daily", day.isoformat())
        manifest.append({"source": "binance_vision", "interval": INTERVAL, "kind": "daily_current_month", **day_item})
        if day_rows is None:
            current_daily_missing.append(day.isoformat())
        else:
            collected.extend(day_rows)
            daily_verified += 1
        time.sleep(0.02)

    ordered, ordering = _deduplicate_sort(collected)
    gaps, segments = _gap_report(ordered)
    missing_set = set(current_daily_missing)
    tail_missing = []
    for day in reversed(current_days):
        if day.isoformat() in missing_set:
            tail_missing.append(day.isoformat())
        else:
            break
    tail_missing.reverse()
    interior_missing = sorted(missing_set - set(tail_missing))
    archive_coverage_complete = (
        len(missing_months) == monthly_fallback_complete
        and not fallback_missing_days
        and not interior_missing
    )
    integrity_ok = archive_coverage_complete and ordering["conflicting_duplicate_count"] == 0 and bool(ordered)
    report = {
        "source": "Binance Vision official Spot historical archives",
        "symbol": SYMBOL_VISION,
        "interval": INTERVAL,
        "requested_start_utc": "2021-01-01T00:00:00+00:00",
        "downloaded_through_last_available_candle_utc": _iso_ms(int(ordered[-1][0])) if ordered else None,
        "current_month_daily_dates_requested": [day.isoformat() for day in current_days],
        "current_month_trailing_daily_archives_not_yet_available": tail_missing,
        "current_month_interior_daily_archives_missing": interior_missing,
        "monthly_archives_expected": len(months),
        "monthly_archives_sha256_verified": monthly_verified,
        "monthly_archives_rebuilt_from_complete_daily_archives": monthly_fallback_complete,
        "monthly_archives_missing": missing_months,
        "daily_archives_sha256_verified": daily_verified,
        "sha256_verified_zip_count": sum(1 for item in manifest if item.get("checksum_validated")),
        "missing_archive_entries": sum(1 for item in manifest if item.get("status") == "MISSING"),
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
            "expected_delta_seconds": 1800,
        },
        "dataset_status": (
            "COMPLETED" if integrity_ok else
            "CONFLICTING_DUPLICATES" if ordering["conflicting_duplicate_count"] else
            "INCOMPLETE_ARCHIVE_COVERAGE" if not archive_coverage_complete else "EMPTY"
        ),
    }
    return ordered, report, manifest


def fetch_binance_us_30m(
    lookback_days: int = BINANCE_US_LOOKBACK_DAYS, now_utc: datetime | None = None
) -> tuple[list[list[Any]], dict[str, Any]]:
    now_utc = now_utc or datetime.now(timezone.utc)
    end_ms = int(now_utc.timestamp() * 1000)
    start_ms = end_ms - lookback_days * 86_400_000
    cursor = start_ms
    raw_rows: list[list[Any]] = []
    requests_count = 0
    while cursor < end_ms:
        response = requests.get(
            BINANCE_US_BASE + "/api/v3/klines",
            params={"symbol": SYMBOL_US, "interval": INTERVAL, "startTime": cursor, "endTime": end_ms - 1, "limit": 1000},
            timeout=30,
        )
        response.raise_for_status()
        payload = response.json()
        requests_count += 1
        if not payload:
            break
        for item in payload:
            open_ms = int(item[0])
            if open_ms + INTERVAL_MS <= end_ms:
                row = [open_ms, float(item[1]), float(item[2]), float(item[3]), float(item[4]), float(item[5])]
                if not all(math.isfinite(float(value)) for value in row[1:]):
                    raise DataIntegrityError("Resposta Binance.US contém OHLCV não finito.")
                raw_rows.append(row)
        next_cursor = int(payload[-1][0]) + INTERVAL_MS
        if next_cursor <= cursor:
            raise DataIntegrityError("Paginação Binance.US não avançou.")
        cursor = next_cursor
        time.sleep(0.04)
    ordered, ordering = _deduplicate_sort(raw_rows)
    gaps, segments = _gap_report(ordered)
    report = {
        "source": "Binance.US REST API",
        "symbol": SYMBOL_US,
        "interval": INTERVAL,
        "requested_lookback_days": lookback_days,
        "requested_start_utc": _iso_ms(start_ms),
        "requested_end_exclusive_utc": _iso_ms(end_ms),
        "api_request_count": requests_count,
        "sha256_archive_checksum": "NOT_APPLICABLE_REST_RESPONSE",
        "candles_before_deduplication": len(raw_rows),
        "candles_after_deduplication": len(ordered),
        **ordering,
        "gap_count": len(gaps),
        "gaps": gaps,
        "continuous_segment_count": len(segments),
        "first_candle_utc": _iso_ms(int(ordered[0][0])) if ordered else None,
        "last_candle_utc": _iso_ms(int(ordered[-1][0])) if ordered else None,
        "policy": {"no_imputation": True, "forward_fill": False, "interpolation": False, "synthetic_candles": 0, "expected_delta_seconds": 1800},
        "dataset_status": (
            "CONFLICTING_DUPLICATES" if ordering["conflicting_duplicate_count"] else
            "COMPLETED" if ordered else "EMPTY"
        ),
    }
    return ordered, report


def _build_indicators(candles: list[list[Any]]) -> dict[str, list[Any]]:
    base = _indicators(candles)
    closes = [float(row[4]) for row in candles]
    lower: list[float | None] = [None] * len(candles)
    for index in range(19, len(candles)):
        window = closes[index - 19:index + 1]
        mean = sum(window) / 20.0
        variance = sum((value - mean) ** 2 for value in window) / 20.0
        lower[index] = mean - 2.0 * math.sqrt(max(0.0, variance))
    base["bb_lower_20_2"] = lower
    base["ema20"] = _ema(closes, 20)
    return base


def generate_mean_rev_signals(candles: list[list[Any]], indicators: dict[str, list[Any]]) -> dict[int, dict[str, Any]]:
    signals: dict[int, dict[str, Any]] = {}
    # A signal at i is filled at i+1 open. All signal conditions use completed bars only.
    for index in range(WARMUP_BARS, len(candles) - 1):
        previous = index - 1
        values = (
            indicators["ema_200"][index],
            indicators["bb_lower_20_2"][previous],
            indicators["rsi"][previous],
            indicators["bb_lower_20_2"][index],
            indicators["atr"][index],
        )
        if any(value is None for value in values):
            continue
        close = float(candles[index][4])
        open_price = float(candles[index][1])
        if (
            close > float(indicators["ema_200"][index])
            and float(candles[previous][4]) < float(indicators["bb_lower_20_2"][previous])
            and float(indicators["rsi"][previous]) < 35.0
            and (close > open_price or close > float(indicators["bb_lower_20_2"][index]))
            and float(indicators["atr"][index]) > 0.0
        ):
            signals[index] = {
                "atr": float(indicators["atr"][index]),
                "ema20_at_signal": float(indicators["ema20"][index]) if indicators["ema20"][index] is not None else None,
                "signal_type": "PRIOR_BB20_2_RSI14_LT35_CURRENT_CONFIRMATION",
            }
    return signals


def _net_mark(close: float, entry_fill: float, quantity: float, entry_fee: float) -> tuple[bool, float]:
    exit_fill = close * (1.0 - SLIPPAGE_PER_SIDE)
    exit_quote = exit_fill * quantity
    pnl = (exit_fill - entry_fill) * quantity - entry_fee - exit_quote * FEE_PER_SIDE
    return pnl > 0.0, pnl


def _telemetry_window(
    post_entry: list[list[Any]], entry_fill: float, atr: float, horizon: int
) -> dict[str, Any] | None:
    if len(post_entry) < horizon:
        return None
    window = post_entry[:horizon]
    quantity = FIXED_NOTIONAL_USD / entry_fill
    entry_fee = FIXED_NOTIONAL_USD * FEE_PER_SIDE
    lows = [float(row[3]) for row in window]
    highs = [float(row[2]) for row in window]
    first_positive = None
    first_stop = None
    net_pnls = []
    for offset, candle in enumerate(window, start=1):
        positive, net = _net_mark(float(candle[4]), entry_fill, quantity, entry_fee)
        net_pnls.append(net)
        if positive and first_positive is None:
            first_positive = offset
        if float(candle[3]) <= entry_fill - STOP_ATR * atr and first_stop is None:
            first_stop = offset
    recovery = first_positive if first_positive is not None and (first_stop is None or first_positive < first_stop) else None
    mae_before_recovery = (
        max(0.0, (entry_fill - min(lows[:recovery])) / atr) if recovery is not None else None
    )
    events = []
    if first_stop is not None:
        events.append((first_stop, 0, "STOP_1_2_ATR"))
    if recovery is not None:
        events.append((recovery, 1, "NET_POSITIVE_CLOSE"))
    first_event = min(events) if events else None
    return {
        "mae_atr": max(0.0, (entry_fill - min(lows)) / atr),
        "mfe_atr": max(0.0, (max(highs) - entry_fill) / atr),
        "first_candle_close_negative_gross": float(window[0][4]) < entry_fill,
        "first_candle_close_negative_net": net_pnls[0] <= 0.0,
        "recovered_to_net_profit_before_stop": recovery is not None,
        "first_net_positive_close_candles": recovery,
        "first_stop_touch_candles": first_stop,
        "mae_before_first_net_recovery_atr": mae_before_recovery,
        "first_event": first_event[2] if first_event else "NONE_WITHIN_WINDOW",
    }


def _mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def _median(values: list[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    middle = len(ordered) // 2
    return ordered[middle] if len(ordered) % 2 else (ordered[middle - 1] + ordered[middle]) / 2.0


def _telemetry_aggregate(rows: list[dict[str, Any]], horizon: int) -> dict[str, Any]:
    items = [row[f"h{horizon}"] for row in rows if row.get(f"h{horizon}") is not None]
    n = len(items)
    recoveries = [item for item in items if item["recovered_to_net_profit_before_stop"]]
    recovery_mae = [float(item["mae_before_first_net_recovery_atr"]) for item in items if item["mae_before_first_net_recovery_atr"] is not None]
    return {
        "complete_windows": n,
        "truncated_windows": len(rows) - n,
        "mae_atr_mean": _mean([float(item["mae_atr"]) for item in items]),
        "mae_atr_median": _median([float(item["mae_atr"]) for item in items]),
        "mfe_atr_mean": _mean([float(item["mfe_atr"]) for item in items]),
        "mfe_atr_median": _median([float(item["mfe_atr"]) for item in items]),
        "pct_first_candle_close_negative_gross": sum(bool(item["first_candle_close_negative_gross"]) for item in items) / n * 100.0 if n else None,
        "pct_first_candle_close_negative_net": sum(bool(item["first_candle_close_negative_net"]) for item in items) / n * 100.0 if n else None,
        "recovery_count": len(recoveries),
        "pct_recovered_to_net_profit_before_stop": len(recoveries) / n * 100.0 if n else None,
        "mae_before_recovery_atr_mean": _mean(recovery_mae),
        "mean_time_to_net_positive_close": _mean([float(item["first_net_positive_close_candles"]) for item in items if item["first_net_positive_close_candles"] is not None]),
        "mean_time_to_stop_touch": _mean([float(item["first_stop_touch_candles"]) for item in items if item["first_stop_touch_candles"] is not None]),
        "first_event_counts": dict(Counter(item["first_event"] for item in items)),
    }


def _close_trade(position: dict[str, Any], raw_exit: float, reason: str, exit_index: int, candles: list[list[Any]]) -> dict[str, Any]:
    exit_fill = raw_exit * (1.0 - SLIPPAGE_PER_SIDE)
    quantity = float(position["quantity"])
    exit_quote = exit_fill * quantity
    gross = (exit_fill - float(position["entry_fill"])) * quantity
    fees = float(position["entry_fee"]) + exit_quote * FEE_PER_SIDE
    net = gross - fees
    return {
        "signal_time_utc": _iso_ms(int(candles[int(position["signal_index"])][0])),
        "entry_time_utc": _iso_ms(int(candles[int(position["entry_index"])][0])),
        "exit_time_utc": _iso_ms(int(candles[exit_index][0])),
        "entry_fill_with_slippage": float(position["entry_fill"]),
        "exit_reference_price": raw_exit,
        "exit_fill_after_slippage": exit_fill,
        "signal_atr": float(position["atr"]),
        "stop_price": float(position["stop_price"]),
        "quantity_btc": quantity,
        "gross_pnl_usd": gross,
        "fees_usd": fees,
        "net_pnl_usd": net,
        "return_pct_fixed_notional": net / FIXED_NOTIONAL_USD * 100.0,
        "bars_held": exit_index - int(position["entry_index"]) + 1,
        "exit_reason": reason,
    }


def _backtest_period_segment(
    candles: list[list[Any]], indicators: dict[str, list[Any]], signals: dict[int, dict[str, Any]],
    local_start: int, local_end: int,
) -> list[dict[str, Any]]:
    trades: list[dict[str, Any]] = []
    position = None
    pending_entry = None
    for index in range(local_start, local_end):
        candle = candles[index]
        open_price, high, low, close = map(float, (candle[1], candle[2], candle[3], candle[4]))
        if pending_entry is not None:
            signal_index, signal = pending_entry
            entry_fill = open_price * (1.0 + SLIPPAGE_PER_SIDE)
            atr = float(signal["atr"])
            position = {
                "signal_index": signal_index,
                "entry_index": index,
                "entry_fill": entry_fill,
                "quantity": FIXED_NOTIONAL_USD / entry_fill,
                "entry_fee": FIXED_NOTIONAL_USD * FEE_PER_SIDE,
                "atr": atr,
                "stop_price": entry_fill - STOP_ATR * atr,
                "ema_exit_pending": False,
            }
            pending_entry = None

        if position is not None:
            stop = float(position["stop_price"])
            exit_raw = None
            reason = None
            # A pending EMA20 market exit is filled at this candle's open.
            # A gap through the resting stop takes precedence.
            if open_price <= stop:
                exit_raw, reason = open_price, "STOP_GAP"
            elif position["ema_exit_pending"]:
                exit_raw, reason = open_price, "EMA20_NEXT_OPEN"
            elif low <= stop:
                exit_raw, reason = stop, "STOP_TOUCH_STOP_FIRST"
            else:
                ema20 = indicators["ema20"][index]
                if ema20 is not None and high >= float(ema20):
                    position["ema_exit_pending"] = True

            if exit_raw is not None:
                trades.append(_close_trade(position, float(exit_raw), str(reason), index, candles))
                position = None

        # Signal is evaluated at this completed bar close; it can only fill at next open.
        if position is None and pending_entry is None and index in signals and index + 1 < local_end:
            pending_entry = (index, signals[index])

    # Liquidate at the end of the evaluation window; positions are never carried
    # through a gap, to the next WF period, or into the independent holdout.
    if position is not None:
        final_index = local_end - 1
        reason = "PERIOD_END_PENDING_EMA_LIQUIDATION" if position["ema_exit_pending"] else "PERIOD_END_LIQUIDATION"
        trades.append(_close_trade(position, float(candles[final_index][4]), reason, final_index, candles))
    return trades


def _trade_metrics(trades: list[dict[str, Any]]) -> dict[str, Any]:
    nets = [float(trade["net_pnl_usd"]) for trade in trades]
    wins = [value for value in nets if value > 0]
    losses = [value for value in nets if value < 0]
    gross_profit = sum(wins)
    gross_loss = abs(sum(losses))
    equity = INITIAL_EQUITY_USD
    peak = equity
    max_dd = 0.0
    max_dd_peak_pct = 0.0
    for value in nets:
        equity += value
        peak = max(peak, equity)
        drawdown = peak - equity
        max_dd = max(max_dd, drawdown)
        if peak > 0:
            max_dd_peak_pct = max(max_dd_peak_pct, drawdown / peak * 100.0)
    return {
        "completed_trade_count": len(trades),
        "net_profit_usd": sum(nets),
        "gross_profit_usd": gross_profit,
        "gross_loss_usd": gross_loss,
        "profit_factor": gross_profit / gross_loss if gross_loss > 0 else None,
        "profit_factor_unbounded_no_losses": bool(gross_profit > 0 and gross_loss == 0),
        "win_rate_pct": len(wins) / len(trades) * 100.0 if trades else None,
        "net_expectancy_usd_per_trade": _mean(nets),
        "max_drawdown_usd": max_dd,
        "max_drawdown_pct_of_peak_equity": max_dd_peak_pct,
        "max_drawdown_pct_of_initial_reference_capital": max_dd / INITIAL_EQUITY_USD * 100.0,
        "ending_equity_usd": equity,
        "mean_bars_held": _mean([float(trade["bars_held"]) for trade in trades]),
        "period_end_liquidation_count": sum(str(trade["exit_reason"]).startswith("PERIOD_END") for trade in trades),
    }


def _windows(candle_count: int) -> list[dict[str, Any]]:
    development_end = int(candle_count * 0.8)
    boundaries = [int(round(index * development_end / 5.0)) for index in range(6)]
    result = [
        {"name": f"WF_{index + 1}", "start_index": boundaries[index], "end_index": boundaries[index + 1], "role": "WALK_FORWARD"}
        for index in range(5)
    ]
    result.append({
        "name": "HOLDOUT_20", "start_index": development_end, "end_index": candle_count,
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
                    item[f"{key}_{subkey}"] = json.dumps(subvalue, separators=(",", ":")) if isinstance(subvalue, (list, dict)) else subvalue
            else:
                item[key] = value
        flattened.append(item)
    fields = sorted({key for row in flattened for key in row})
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(flattened)


def audit_dataset(
    candles: list[list[Any]], dataset_key: str, integrity: dict[str, Any], out_dir: Path
) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    gaps, segments = _gap_report(candles)
    windows = _windows(len(candles))
    prepared = []
    warmup_bars_discarded = 0
    short_segments_discarded = []
    for segment_number, (seg_start, seg_end) in enumerate(segments, start=1):
        segment = candles[seg_start:seg_end]
        if len(segment) <= WARMUP_BARS:
            warmup_bars_discarded += len(segment)
            short_segments_discarded.append({
                "segment": segment_number, "candles": len(segment),
                "status": "DISCARDED_ENTIRE_SEGMENT_BELOW_1000_CANDLE_WARMUP",
                "start_utc": _iso_ms(int(segment[0][0])),
                "end_utc": _iso_ms(int(segment[-1][0])),
            })
            prepared.append({"segment_number": segment_number, "start": seg_start, "end": seg_end, "candles": segment, "indicators": None, "signals": None})
            continue
        indicators = _build_indicators(segment)
        signals = generate_mean_rev_signals(segment, indicators)
        warmup_bars_discarded += WARMUP_BARS
        prepared.append({"segment_number": segment_number, "start": seg_start, "end": seg_end, "candles": segment, "indicators": indicators, "signals": signals})

    scorecards: dict[str, Any] = {}
    scorecard_rows = []
    all_trade_rows = []
    telemetry_rows = []
    period_signal_counts = {}
    period_telemetry = {}
    for window in windows:
        wstart, wend = int(window["start_index"]), int(window["end_index"])
        period_trades = []
        period_signals = []
        for item in prepared:
            if item["indicators"] is None:
                continue
            seg_start = int(item["start"])
            seg_end = int(item["end"])
            local_start = max(WARMUP_BARS, wstart - seg_start, 0)
            local_end = min(wend - seg_start, seg_end - seg_start)
            if local_end <= local_start:
                continue
            segment = item["candles"]
            indicators = item["indicators"]
            signals = item["signals"]
            # Per-signal MAE/MFE diagnostics are isolated to this evaluation window
            # and continuous segment. They do not represent a portfolio.
            for signal_index, signal in signals.items():
                if not (local_start <= signal_index < local_end - 1):
                    continue
                entry_index = signal_index + 1
                entry_fill = float(segment[entry_index][1]) * (1.0 + SLIPPAGE_PER_SIDE)
                atr = float(signal["atr"])
                post = segment[entry_index:local_end]
                row = {
                    "dataset": dataset_key, "period": window["name"],
                    "signal_time_utc": _iso_ms(int(segment[signal_index][0])),
                    "entry_time_utc": _iso_ms(int(segment[entry_index][0])),
                    "entry_fill": entry_fill, "signal_atr": atr,
                    "signal_type": signal["signal_type"],
                }
                for horizon in HORIZONS:
                    row[f"h{horizon}"] = _telemetry_window(post, entry_fill, atr, horizon)
                period_signals.append(row)
                telemetry_rows.append(row)

            trades = _backtest_period_segment(segment, indicators, signals, local_start, local_end)
            for trade in trades:
                trade.update({"dataset": dataset_key, "period": window["name"], "segment": item["segment_number"]})
            period_trades.extend(trades)
            all_trade_rows.extend(trades)

        metrics = _trade_metrics(period_trades)
        insufficient = metrics["completed_trade_count"] < MIN_TRADES_PER_PERIOD
        pf_ok = (
            metrics["profit_factor_unbounded_no_losses"]
            or (metrics["profit_factor"] is not None and metrics["profit_factor"] > PF_THRESHOLD)
        )
        expectancy_ok = metrics["net_expectancy_usd_per_trade"] is not None and metrics["net_expectancy_usd_per_trade"] > 0.0
        drawdown_ok = metrics["max_drawdown_pct_of_initial_reference_capital"] <= MAX_DRAWDOWN_PCT_REFERENCE_CAPITAL
        scorecard_rows.append({
            "dataset": dataset_key, "period": window["name"],
            **metrics,
            "sample_gate": "PASS" if not insufficient else "INSUFFICIENT_SAMPLE",
            "profit_factor_gate": pf_ok,
            "expectancy_gate": expectancy_ok,
            "drawdown_gate": drawdown_ok,
        })
        scorecards[window["name"]] = {
            **metrics,
            "sample_gate": "PASS" if not insufficient else "INSUFFICIENT_SAMPLE",
            "profit_factor_gate": pf_ok,
            "expectancy_gate": expectancy_ok,
            "drawdown_gate": drawdown_ok,
        }
        period_signal_counts[window["name"]] = len(period_signals)
        period_telemetry[window["name"]] = {
            "signal_count": len(period_signals),
            "horizons": {str(h): _telemetry_aggregate(period_signals, h) for h in HORIZONS},
        }

    statuses = [scorecards[name] for name in PERIOD_NAMES]
    if integrity.get("dataset_status") != "COMPLETED":
        overall_status = "DATA_INTEGRITY_REVIEW"
    elif any(item["sample_gate"] == "INSUFFICIENT_SAMPLE" for item in statuses):
        overall_status = "INSUFFICIENT_SAMPLE"
    elif not all(item["profit_factor_gate"] and item["expectancy_gate"] and item["drawdown_gate"] for item in statuses):
        overall_status = "REJECTED"
    else:
        overall_status = "APPROVED"
    report = {
        "delivery": "PR #76 — MEAN_REV_A1_30M frozen research audit",
        "dataset": dataset_key,
        "interval": INTERVAL,
        "dataset_status": integrity.get("dataset_status"),
        "candle_count": len(candles),
        "integrity": integrity,
        "warmup": {
            "required_continuous_candles": WARMUP_BARS,
            "warmup_candles_discarded": warmup_bars_discarded,
            "continuous_segments_total": len(segments),
            "segments_discarded_entirely_below_warmup": len(short_segments_discarded),
            "discarded_segment_details": short_segments_discarded,
            "eligible_bars_after_warmup": sum(max(0, (end - start) - WARMUP_BARS) for start, end in segments),
            "indicators_reinitialized_after_every_gap": True,
            "trade_state_carried_across_gaps": False,
        },
        "split": {
            "method": "Chronological 80% development split into five equal consecutive WF periods; final 20% held back as independent holdout.",
            "periods": windows,
            "positions_carried_across_period_boundaries": False,
            "indicator_history_before_period_start_used_only_as_past_context": True,
            "period_end_positions_liquidated_at_last_close_with_exit_costs": True,
        },
        "frozen_strategy": {
            "id": "MEAN_REV_A1_30M",
            "regime": "Completed signal candle close > EMA200.",
            "exhaustion": "Immediately previous completed candle close < BB lower (20, 2.0 population standard deviations) AND RSI14 <35.",
            "confirmation": "Current completed candle close > open OR close > current BB lower (20, 2.0).",
            "entry": "Next candle open multiplied by (1 + 0.0005) entry slippage.",
            "exit": "Initial stop = entry fill - 1.2 x ATR14 measured on signal candle. After entry, a completed candle whose high touches current EMA20 schedules exit at the next candle open.",
            "same_candle_ambiguity": "If stop is touched on a candle which also touches EMA20, stop wins. A stop gap at the next open also wins over a scheduled EMA20 exit.",
            "breakeven": "DISABLED",
            "costs": {"commission_per_side": FEE_PER_SIDE, "slippage_per_side": SLIPPAGE_PER_SIDE, "round_trip_bps_at_flat_price": ROUND_TRIP_BPS},
            "notional_usd_per_trade": FIXED_NOTIONAL_USD,
            "reference_initial_capital_usd": INITIAL_EQUITY_USD,
            "long_only": True,
            "one_position_at_a_time": True,
            "known_1h_holdout": "PR #75 1h holdout is known evidence and is not used, pooled, or re-evaluated in this 30m experiment.",
            "1h_filter_sensitivity": "FORMALLY_OUT_OF_SCOPE_UNTIL_PR76_CLOSES",
        },
        "approval_rule": {
            "completed_trades_each_of_six_periods_minimum": MIN_TRADES_PER_PERIOD,
            "profit_factor_strictly_greater_than": PF_THRESHOLD,
            "net_expectancy_strictly_positive": True,
            "maximum_drawdown_pct_of_initial_reference_capital": MAX_DRAWDOWN_PCT_REFERENCE_CAPITAL,
            "all_six_periods_must_pass": True,
        },
        "period_signal_counts": period_signal_counts,
        "mae_mfe_by_period": period_telemetry,
        "scorecards": scorecards,
        "overall_status": overall_status,
        "promotion_approved": overall_status == "APPROVED",
        "artifacts": {
            "trades_csv": f"{dataset_key}_trades.csv",
            "scorecard_csv": f"{dataset_key}_scorecard.csv",
            "mae_mfe_csv": f"{dataset_key}_mae_mfe.csv",
        },
    }
    _flatten_csv(out_dir / report["artifacts"]["trades_csv"], all_trade_rows)
    _flatten_csv(out_dir / report["artifacts"]["scorecard_csv"], scorecard_rows)
    _flatten_csv(out_dir / report["artifacts"]["mae_mfe_csv"], telemetry_rows)
    return report


def run_delivery(out_dir: Path, binance_us_days: int = BINANCE_US_LOOKBACK_DAYS, now_utc: datetime | None = None) -> dict[str, Any]:
    now_utc = now_utc or datetime.now(timezone.utc)
    out_dir.mkdir(parents=True, exist_ok=True)
    report = {
        "generated_at_utc": now_utc.isoformat(),
        "delivery": "PR #76 — MEAN_REV_A1_30M",
        "governance": {
            "research_only": True,
            "live_trader_modified": False,
            "live_trading_authorized": False,
            "orders_submitted": False,
            "real_money_blocked": True,
            "strategy_parameters_frozen_before_holdout_evaluation": True,
            "holdout_known_evidence_1h_excluded": True,
            "no_1h_filter_sensitivity_in_this_delivery": True,
        },
        "datasets": {},
    }
    vision_candles = []
    vision_status = "FETCH_FAILED"
    archive_manifest = []
    try:
        vision_candles, integrity, archive_manifest = fetch_binance_vision_30m(now_utc)
        vision_status = integrity["dataset_status"]
        report["datasets"]["binance_vision_BTCUSDT_30m"] = audit_dataset(
            vision_candles, "binance_vision_BTCUSDT_30m", integrity, out_dir
        )
    except Exception as exc:
        report["datasets"]["binance_vision_BTCUSDT_30m"] = {
            "dataset_status": "FETCH_OR_ANALYSIS_FAILED",
            "error": f"{type(exc).__name__}: {exc}",
            "promotion_approved": False,
        }

    try:
        us_candles, us_integrity = fetch_binance_us_30m(binance_us_days, now_utc)
        report["datasets"]["binance_us_BTCUSD_30m"] = audit_dataset(
            us_candles, "binance_us_BTCUSD_30m", us_integrity, out_dir
        )
    except Exception as exc:
        report["datasets"]["binance_us_BTCUSD_30m"] = {
            "dataset_status": "FETCH_OR_ANALYSIS_FAILED",
            "error": f"{type(exc).__name__}: {exc}",
            "promotion_approved": False,
        }

    report["vision_archive_manifest_csv"] = "pr76_vision_30m_archive_manifest.csv"
    report["overall_status"] = (
        "COMPLETED" if all(item.get("dataset_status") == "COMPLETED" for item in report["datasets"].values())
        else "PARTIAL_OR_FAILED_REQUIRES_REVIEW"
    )
    (out_dir / "pr76-delivery-summary.json").write_text(
        json.dumps(report, indent=2, allow_nan=False), encoding="utf-8"
    )
    _flatten_csv(out_dir / "pr76_vision_30m_archive_manifest.csv", archive_manifest)
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="PR #76 frozen MEAN_REV_A1_30M research audit.")
    parser.add_argument("--out", default="pr76-audit-artifacts")
    parser.add_argument("--binance-us-days", type=int, default=BINANCE_US_LOOKBACK_DAYS)
    args = parser.parse_args()
    if args.binance_us_days <= 0:
        parser.error("--binance-us-days must be positive")
    report = run_delivery(Path(args.out), args.binance_us_days)
    print(json.dumps({
        "overall_status": report["overall_status"],
        "datasets": {
            name: {
                "status": item.get("dataset_status"),
                "candles": item.get("candle_count"),
                "signals_by_period": item.get("period_signal_counts"),
                "trades_by_period": {period: metrics.get("completed_trade_count") for period, metrics in item.get("scorecards", {}).items()},
                "overall_strategy_status": item.get("overall_status"),
                "warmup": item.get("warmup"),
            }
            for name, item in report["datasets"].items()
        },
        "report": str(Path(args.out) / "pr76-delivery-summary.json"),
    }, indent=2))
    if report["overall_status"] != "COMPLETED":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
