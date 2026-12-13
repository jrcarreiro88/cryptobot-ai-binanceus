"""PR #75 delivery 1: Binance Vision ingestion and GUARDED MAE/MFE telemetry.

Research-only module. It never imports or calls live_trader and never submits orders.
Datasets are kept separate: Binance Vision BTCUSDT Spot and Binance.US BTCUSD.
All historical archive ZIPs are SHA-256 checked before extraction. No candle is
forward-filled, interpolated, or synthesized.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import re
import time
import zipfile
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import requests

from pine_scalping_strategy import _indicators
from pine_trend_cont_guarded_strategy import STRATEGY_ID, signal_at as guarded_signal_at
from pr75_family_ab_audit import run_family_audit

VISION_BASE = "https://data.binance.vision/data"
BINANCE_US_BASE = "https://api.binance.us"
VISION_SYMBOL = "BTCUSDT"
BINANCE_US_SYMBOL = "BTCUSD"
INTERVALS = {"1h": 3_600_000, "4h": 14_400_000}
BINANCE_US_LOOKBACK_DAYS = 662
VISION_START = date(2021, 1, 1)
TIMESTAMP_CUTOFF = datetime(2025, 1, 1, tzinfo=timezone.utc)
CUTOFF_MS = int(TIMESTAMP_CUTOFF.timestamp() * 1000)
CUTOFF_US = CUTOFF_MS * 1000
MIN_WARMUP_BARS = 210
TELEMETRY_HORIZONS = (1, 3, 6, 12)
FIXED_NOTIONAL_USD = 19.0
DEFAULT_FEE_PER_SIDE = 0.0002
DEFAULT_SLIPPAGE_PER_SIDE = 0.0005


class ArchiveIntegrityError(RuntimeError):
    pass


class DataQualityError(ValueError):
    pass


def _iso_ms(value: int) -> str:
    return datetime.fromtimestamp(value / 1000.0, tz=timezone.utc).isoformat()


def _request_bytes(url: str, *, missing_ok: bool = False, timeout: int = 60) -> bytes | None:
    last_error: Exception | None = None
    for attempt in range(5):
        try:
            response = requests.get(url, timeout=timeout)
            if response.status_code == 404 and missing_ok:
                return None
            response.raise_for_status()
            return response.content
        except requests.RequestException as exc:
            last_error = exc
            if isinstance(exc, requests.HTTPError) and exc.response is not None:
                status = exc.response.status_code
                if 400 <= status < 500 and status not in (408, 429):
                    raise
            if attempt == 4:
                raise
            time.sleep(min(2 ** attempt, 12))
    raise RuntimeError(f"Falha ao baixar {url}: {last_error}")


def normalize_spot_timestamp(raw_value: str | int, field_name: str = "timestamp") -> int:
    """Normalize Binance Spot timestamps to epoch milliseconds using the 2025-01-01 boundary."""
    raw = int(raw_value)
    digits = len(str(abs(raw)))
    if raw < CUTOFF_MS:
        if digits != 13:
            raise DataQualityError(
                f"{field_name}: esperado timestamp Spot em ms com 13 dígitos antes de 2025-01-01; recebido {raw}."
            )
        return raw
    if raw >= CUTOFF_US:
        if digits != 16:
            raise DataQualityError(
                f"{field_name}: esperado timestamp Spot em µs com 16 dígitos desde 2025-01-01; recebido {raw}."
            )
        return raw // 1000
    raise DataQualityError(
        f"{field_name}: timestamp não corresponde a ms antes de 2025 nem µs a partir de 2025: {raw}."
    )


def _parse_checksum(payload: bytes, archive_name: str) -> str:
    text = payload.decode("utf-8-sig").strip()
    if not text:
        raise ArchiveIntegrityError(f"CHECKSUM vazio para {archive_name}.")
    token = text.split()[0].lower()
    if not re.fullmatch(r"[0-9a-f]{64}", token):
        raise ArchiveIntegrityError(f"Formato CHECKSUM inválido para {archive_name}: {text[:120]!r}")
    return token


def _parse_kline_zip(
    zip_payload: bytes,
    *,
    source: str,
    interval: str,
) -> tuple[list[list[Any]], dict[str, Any]]:
    rows: list[list[Any]] = []
    raw_count = 0
    with zipfile.ZipFile(io.BytesIO(zip_payload)) as archive:
        csv_names = [name for name in archive.namelist() if name.lower().endswith(".csv")]
        if len(csv_names) != 1:
            raise ArchiveIntegrityError(
                f"Esperado exatamente um CSV dentro do ZIP; encontrados {csv_names}."
            )
        with archive.open(csv_names[0]) as stream:
            text_stream = io.TextIOWrapper(stream, encoding="utf-8-sig", newline="")
            reader = csv.reader(text_stream)
            for line_number, fields in enumerate(reader, start=1):
                if not fields:
                    continue
                if line_number == 1 and not fields[0].strip().lstrip("-").isdigit():
                    continue
                if len(fields) != 12:
                    raise DataQualityError(
                        f"{csv_names[0]} linha {line_number}: esperado 12 colunas kline; recebido {len(fields)}."
                    )
                raw_count += 1
                if source == "binance_vision":
                    open_ms = normalize_spot_timestamp(fields[0], "open_time")
                    close_ms = normalize_spot_timestamp(fields[6], "close_time")
                else:
                    open_ms = int(fields[0])
                    close_ms = int(fields[6])
                duration = INTERVALS[interval]
                if close_ms < open_ms or close_ms - open_ms > duration:
                    raise DataQualityError(
                        f"Intervalo open/close inválido em {csv_names[0]} linha {line_number}."
                    )
                rows.append([
                    open_ms, float(fields[1]), float(fields[2]), float(fields[3]),
                    float(fields[4]), float(fields[5]),
                ])
    return rows, {"csv_member": csv_names[0], "raw_rows": raw_count}


def fetch_verified_vision_archive(
    interval: str,
    archive_kind: str,
    period: str,
) -> tuple[list[list[Any]] | None, dict[str, Any]]:
    """Download one Vision ZIP and its sibling CHECKSUM; verify before CSV extraction."""
    if interval not in INTERVALS or archive_kind not in ("monthly", "daily"):
        raise ValueError("Intervalo ou tipo de arquivo inválido.")
    file_stem = f"{VISION_SYMBOL}-{interval}-{period}"
    relative = f"spot/{archive_kind}/klines/{VISION_SYMBOL}/{interval}/{file_stem}.zip"
    zip_url = f"{VISION_BASE}/{relative}"
    checksum_url = zip_url + ".CHECKSUM"
    zip_payload = _request_bytes(zip_url, missing_ok=True)
    if zip_payload is None:
        return None, {
            "archive": relative,
            "status": "MISSING",
            "checksum_validated": False,
        }
    checksum_payload = _request_bytes(checksum_url)
    expected_sha256 = _parse_checksum(checksum_payload or b"", file_stem + ".zip")
    actual_sha256 = hashlib.sha256(zip_payload).hexdigest()
    if actual_sha256 != expected_sha256:
        raise ArchiveIntegrityError(
            f"SHA-256 divergente em {file_stem}.zip: esperado {expected_sha256}, recebido {actual_sha256}."
        )

    candles, parse_info = _parse_kline_zip(
        zip_payload, source="binance_vision", interval=interval
    )
    return candles, {
        "archive": relative + ".zip",
        "checksum_url": checksum_url,
        "expected_sha256": expected_sha256,
        "actual_sha256": actual_sha256,
        "checksum_validated": True,
        "zip_size_bytes": len(zip_payload),
        "rows": len(candles),
        "status": "VERIFIED",
        **parse_info,
    }


def _month_starts(start: date, stop_exclusive: date) -> list[date]:
    months: list[date] = []
    cursor = date(start.year, start.month, 1)
    while cursor < stop_exclusive:
        months.append(cursor)
        if cursor.month == 12:
            cursor = date(cursor.year + 1, 1, 1)
        else:
            cursor = date(cursor.year, cursor.month + 1, 1)
    return months


def _dates_in_month(month_start: date, last_day: date) -> list[date]:
    cursor = month_start
    dates: list[date] = []
    while cursor <= last_day and cursor.month == month_start.month:
        dates.append(cursor)
        cursor += timedelta(days=1)
    return dates


def _deduplicate_and_sort(
    candles: list[list[Any]],
) -> tuple[list[list[Any]], dict[str, Any]]:
    by_open: dict[int, list[Any]] = {}
    duplicates = 0
    conflicts: list[dict[str, Any]] = []
    out_of_order = 0
    previous: int | None = None

    for row in candles:
        open_time = int(row[0])
        if previous is not None and open_time < previous:
            out_of_order += 1
        previous = open_time
        existing = by_open.get(open_time)
        if existing is None:
            by_open[open_time] = row
        else:
            duplicates += 1
            if existing[1:6] != row[1:6]:
                conflicts.append({
                    "open_time_utc": _iso_ms(open_time),
                    "first_ohlcv": existing[1:6],
                    "duplicate_ohlcv": row[1:6],
                })

    ordered = [by_open[key] for key in sorted(by_open)]
    return ordered, {
        "duplicate_rows_removed": duplicates,
        "conflicting_duplicate_count": len(conflicts),
        "conflicting_duplicates": conflicts,
        "out_of_order_rows_in_ingestion_sequence": out_of_order,
        "monotonic_after_sort_and_deduplication": all(
            ordered[i][0] < ordered[i + 1][0] for i in range(len(ordered) - 1)
        ),
    }


def _gap_report(candles: list[list[Any]], interval: str) -> tuple[list[dict[str, Any]], list[tuple[int, int]]]:
    expected = INTERVALS[interval]
    gaps: list[dict[str, Any]] = []
    boundaries = [0]
    for index in range(1, len(candles)):
        previous = int(candles[index - 1][0])
        current = int(candles[index][0])
        delta = current - previous
        if delta != expected:
            boundaries.append(index)
            gaps.append({
                "previous_candle_open_utc": _iso_ms(previous),
                "next_candle_open_utc": _iso_ms(current),
                "observed_delta_seconds": delta / 1000.0,
                "expected_delta_seconds": expected / 1000.0,
                "estimated_missing_candles": (
                    delta // expected - 1
                    if delta > 0 and delta % expected == 0 else None
                ),
            })
    boundaries.append(len(candles))
    segments = [
        (boundaries[i], boundaries[i + 1])
        for i in range(len(boundaries) - 1)
        if boundaries[i + 1] > boundaries[i]
    ]
    return gaps, segments


def _vision_month_daily_plan(now_utc: datetime) -> tuple[list[date], list[date]]:
    current_month = date(now_utc.year, now_utc.month, 1)
    monthly = _month_starts(VISION_START, current_month)
    # Binance says daily archives are available on the following day. Probe
    # through yesterday; a missing trailing date is reported as not yet
    # published, while a missing date followed by later files is an interior gap.
    latest_daily_date = now_utc.date() - timedelta(days=1)
    daily = (
        _dates_in_month(current_month, latest_daily_date)
        if latest_daily_date >= current_month else []
    )
    return monthly, daily


def fetch_binance_vision_dataset(
    interval: str,
    now_utc: datetime | None = None,
) -> tuple[list[list[Any]], dict[str, Any], list[dict[str, Any]]]:
    """Ingest BTCUSDT Spot from Jan-2021; monthly files plus current-month daily files."""
    if interval not in INTERVALS:
        raise ValueError(f"Intervalo Spot não suportado: {interval}")
    now_utc = now_utc or datetime.now(timezone.utc)
    monthly_plan, daily_plan = _vision_month_daily_plan(now_utc)
    collected: list[list[Any]] = []
    manifest: list[dict[str, Any]] = []
    missing_monthly: list[str] = []
    fallback_days_missing: list[str] = []
    current_daily_missing: list[str] = []
    current_daily_verified: list[str] = []
    monthly_verified = 0
    daily_verified = 0
    monthly_fallback_count = 0
    expected_monthly_count = len(monthly_plan)

    for month in monthly_plan:
        period = f"{month.year:04d}-{month.month:02d}"
        rows, entry = fetch_verified_vision_archive(interval, "monthly", period)
        manifest.append({"source": "binance_vision", "interval": interval, "kind": "monthly", **entry})
        if rows is not None:
            collected.extend(rows)
            monthly_verified += 1
            continue

        missing_monthly.append(period)
        # A missing monthly archive is not silently ignored: explicitly attempt
        # every daily file in that month, preserving the exact date coverage.
        next_month = date(month.year + (month.month == 12), 1 if month.month == 12 else month.month + 1, 1)
        month_last_day = next_month - timedelta(days=1)
        daily_rows: list[list[Any]] = []
        month_complete = True
        for day in _dates_in_month(month, month_last_day):
            day_text = day.isoformat()
            day_candles, daily_entry = fetch_verified_vision_archive(interval, "daily", day_text)
            manifest.append({
                "source": "binance_vision", "interval": interval,
                "kind": "daily_monthly_fallback", **daily_entry,
            })
            if day_candles is None:
                month_complete = False
                fallback_days_missing.append(day_text)
            else:
                daily_rows.extend(day_candles)
                daily_verified += 1
            time.sleep(0.015)
        if month_complete:
            monthly_fallback_count += 1
            collected.extend(daily_rows)

    for day in daily_plan:
        day_text = day.isoformat()
        day_candles, entry = fetch_verified_vision_archive(interval, "daily", day_text)
        manifest.append({"source": "binance_vision", "interval": interval, "kind": "daily_current_month", **entry})
        if day_candles is None:
            current_daily_missing.append(day_text)
        else:
            collected.extend(day_candles)
            daily_verified += 1
            current_daily_verified.append(day_text)
        time.sleep(0.015)

    ordered, ordering = _deduplicate_and_sort(collected)
    gaps, segments = _gap_report(ordered, interval)
    expected_daily_count = len(daily_plan)
    current_daily_missing_set = set(current_daily_missing)
    current_daily_tail_unavailable: list[str] = []
    for day in reversed(daily_plan):
        day_text = day.isoformat()
        if day_text in current_daily_missing_set:
            current_daily_tail_unavailable.append(day_text)
        else:
            break
    current_daily_tail_unavailable.reverse()
    current_daily_interior_missing = sorted(
        current_daily_missing_set - set(current_daily_tail_unavailable)
    )
    archive_coverage_complete_through_last_available = (
        len(missing_monthly) == monthly_fallback_count
        and not fallback_days_missing
        and not current_daily_interior_missing
        and monthly_verified + monthly_fallback_count == expected_monthly_count
    )
    data_coverage_complete = (
        archive_coverage_complete_through_last_available
        and not current_daily_tail_unavailable
    )
    report = {
        "source": "Binance Vision official public archive",
        "market": "SPOT",
        "symbol": VISION_SYMBOL,
        "interval": interval,
        "requested_start_utc": "2021-01-01T00:00:00+00:00",
        "archive_strategy": "monthly for completed months; daily for the current partial month; daily fallback is explicit for a missing monthly ZIP",
        "current_month_daily_safety_lag_days": 1,
        "current_month_daily_dates_requested": [day.isoformat() for day in daily_plan],
        "monthly_archives_expected": expected_monthly_count,
        "monthly_archives_checksum_validated": monthly_verified,
        "monthly_archives_fallback_to_daily_complete": monthly_fallback_count,
        "monthly_archives_missing": missing_monthly,
        "daily_archives_checksum_validated": daily_verified,
        "current_month_daily_archives_expected": expected_daily_count,
        "daily_archives_missing": sorted(set(fallback_days_missing)),
        "checksum_validated_archive_count": sum(1 for item in manifest if item.get("checksum_validated")),
        "missing_archive_entry_count": sum(1 for item in manifest if item.get("status") == "MISSING"),
        "archive_coverage_complete_for_requested_dates": data_coverage_complete,
        "candles_before_deduplication": len(collected),
        "candles_after_deduplication": len(ordered),
        **ordering,
        "gap_count": len(gaps),
        "gaps": gaps,
        "continuous_series_count": len(segments),
        "no_imputation": {
            "policy": "NO_IMPUTATION",
            "forward_fill": False,
            "interpolation": False,
            "synthetic_candles": 0,
            "indicator_warmup_restart_after_each_gap": True,
            "trade_state_carried_across_gaps": False,
        },
        "timestamp_normalization": {
            "cutover_utc": "2025-01-01T00:00:00+00:00",
            "raw_unit_before_cutover": "13-digit milliseconds",
            "raw_unit_from_cutover": "16-digit microseconds",
            "canonical_unit": "epoch milliseconds",
            "records_normalized_from_milliseconds": sum(1 for row in ordered if int(row[0]) < CUTOFF_MS),
            "records_normalized_from_microseconds": sum(1 for row in ordered if int(row[0]) >= CUTOFF_MS),
            "timestamp_boundary_validation_applied_to_every_open_and_close_time": True,
        },
        "first_candle_utc": _iso_ms(int(ordered[0][0])) if ordered else None,
        "last_candle_utc": _iso_ms(int(ordered[-1][0])) if ordered else None,
    }
    if ordering["conflicting_duplicate_count"]:
        report["dataset_status"] = "CONFLICTING_DUPLICATES"
    elif not archive_coverage_complete_through_last_available:
        report["dataset_status"] = "INCOMPLETE_ARCHIVE_COVERAGE"
    elif not ordered:
        report["dataset_status"] = "EMPTY"
    else:
        report["dataset_status"] = "COMPLETED"
    return ordered, report, manifest


def fetch_binance_us_dataset(
    interval: str,
    lookback_days: int = BINANCE_US_LOOKBACK_DAYS,
    now_utc: datetime | None = None,
) -> tuple[list[list[Any]], dict[str, Any]]:
    """Fetch BTCUSD from the Binance.US REST klines endpoint, without Vision mixing."""
    if interval not in INTERVALS:
        raise ValueError(f"Intervalo Binance.US não suportado: {interval}")
    now_utc = now_utc or datetime.now(timezone.utc)
    end_ms = int(now_utc.timestamp() * 1000)
    start_ms = end_ms - lookback_days * 86_400_000
    cursor = start_ms
    raw_candles: list[list[Any]] = []
    requests_count = 0

    while cursor < end_ms:
        url = BINANCE_US_BASE + "/api/v3/klines"
        params = {
            "symbol": BINANCE_US_SYMBOL,
            "interval": interval,
            "startTime": cursor,
            "endTime": end_ms - 1,
            "limit": 1000,
        }
        response_payload: list[Any] | None = None
        last_error: Exception | None = None
        for attempt in range(5):
            try:
                response = requests.get(url, params=params, timeout=30)
                response.raise_for_status()
                response_payload = response.json()
                break
            except requests.RequestException as exc:
                last_error = exc
                if isinstance(exc, requests.HTTPError) and exc.response is not None:
                    status = exc.response.status_code
                    if 400 <= status < 500 and status not in (408, 429):
                        raise
                if attempt == 4:
                    raise
                time.sleep(min(2 ** attempt, 12))
        if response_payload is None:
            raise RuntimeError(f"Binance.US API não respondeu: {last_error}")
        requests_count += 1
        if not response_payload:
            break
        for row in response_payload:
            open_ms = int(row[0])
            if open_ms + INTERVALS[interval] <= end_ms:
                raw_candles.append([
                    open_ms, float(row[1]), float(row[2]), float(row[3]),
                    float(row[4]), float(row[5]),
                ])
        next_cursor = int(response_payload[-1][0]) + INTERVALS[interval]
        if next_cursor <= cursor:
            raise RuntimeError("Paginação Binance.US não avançou.")
        cursor = next_cursor
        time.sleep(0.04)

    ordered, ordering = _deduplicate_and_sort(raw_candles)
    gaps, segments = _gap_report(ordered, interval)
    report = {
        "source": "Binance.US REST API",
        "market": "SPOT",
        "symbol": BINANCE_US_SYMBOL,
        "interval": interval,
        "requested_lookback_days": lookback_days,
        "requested_start_utc": _iso_ms(start_ms),
        "requested_end_exclusive_utc": _iso_ms(end_ms),
        "api_requests": requests_count,
        "checksum_validated_archive_count": None,
        "checksum_applicability": "Not applicable to REST API responses; no ZIP archive was consumed.",
        "candles_before_deduplication": len(raw_candles),
        "candles_after_deduplication": len(ordered),
        **ordering,
        "gap_count": len(gaps),
        "gaps": gaps,
        "continuous_series_count": len(segments),
        "no_imputation": {
            "policy": "NO_IMPUTATION",
            "forward_fill": False,
            "interpolation": False,
            "synthetic_candles": 0,
            "indicator_warmup_restart_after_each_gap": True,
            "trade_state_carried_across_gaps": False,
        },
        "timestamp_normalization": {
            "raw_exchange_unit": "milliseconds",
            "canonical_unit": "epoch milliseconds",
            "records_normalized": len(ordered),
            "conversion_required": False,
        },
        "first_candle_utc": _iso_ms(int(ordered[0][0])) if ordered else None,
        "last_candle_utc": _iso_ms(int(ordered[-1][0])) if ordered else None,
        "dataset_status": (
            "CONFLICTING_DUPLICATES"
            if ordering["conflicting_duplicate_count"]
            else "COMPLETED" if ordered else "EMPTY"
        ),
    }
    return ordered, report


def _is_net_positive_close(
    close: float,
    entry_price: float,
    quantity: float,
    entry_fee: float,
    fee_rate: float,
    slippage: float,
) -> tuple[bool, float]:
    exit_price = close * (1.0 - slippage)
    exit_quote = exit_price * quantity
    net_pnl = (exit_price - entry_price) * quantity - entry_fee - exit_quote * fee_rate
    return net_pnl > 0.0, net_pnl


def _trade_window_metrics(
    post_entry: list[list[Any]],
    *,
    entry_price: float,
    atr: float,
    stop_price: float,
    target_price: float,
    notional: float,
    fee_rate: float,
    slippage: float,
    horizon: int,
) -> dict[str, Any] | None:
    if len(post_entry) < horizon:
        return None
    window = post_entry[:horizon]
    quantity = notional / entry_price
    entry_fee = notional * fee_rate
    lows = [float(row[3]) for row in window]
    highs = [float(row[2]) for row in window]
    mae = max(0.0, (entry_price - min(lows)) / atr)
    mfe = max(0.0, (max(highs) - entry_price) / atr)
    first_positive: int | None = None
    first_stop: int | None = None
    first_target: int | None = None
    close_net_pnls: list[float] = []
    for offset, candle in enumerate(window, start=1):
        is_positive, net_pnl = _is_net_positive_close(
            float(candle[4]), entry_price, quantity, entry_fee, fee_rate, slippage
        )
        close_net_pnls.append(net_pnl)
        if is_positive and first_positive is None:
            first_positive = offset
        if float(candle[3]) <= stop_price and first_stop is None:
            first_stop = offset
        if float(candle[2]) >= target_price and first_target is None:
            first_target = offset

    first_close_negative_net = close_net_pnls[0] <= 0.0
    first_close_negative_gross = float(window[0][4]) < entry_price
    first_low_below_entry = float(window[0][3]) < entry_price
    # If the stop and a net-positive close occur in the same OHLC candle,
    # intrabar order is unknowable. Resolve conservatively as stop-first.
    effective_recovery = (
        first_positive
        if first_positive is not None
        and (first_stop is None or first_positive < first_stop)
        else None
    )
    recovered = effective_recovery is not None
    if recovered:
        lows_before_recovery = lows[:effective_recovery]
        mae_before_recovery = max(0.0, (entry_price - min(lows_before_recovery)) / atr)
    else:
        mae_before_recovery = None

    events = [
        (offset, event, priority)
        for offset, event, priority in (
            (first_stop, "INITIAL_STOP", 0),
            (effective_recovery, "NET_PROFIT_CLOSE", 1),
        )
        if offset is not None
    ]
    first_event = min(events, default=None, key=lambda item: (item[0], item[2]))
    return {
        "horizon_candles": horizon,
        "complete_window": True,
        "mae_atr": mae,
        "mfe_atr": mfe,
        "mae_before_first_net_recovery_atr": mae_before_recovery,
        "recovered_to_net_profit_within_window": recovered,
        "first_net_positive_close_candles": effective_recovery,
        "first_initial_stop_hit_candles": first_stop,
        "first_target_touch_candles": first_target,
        "first_event": first_event[1] if first_event else "NONE_WITHIN_WINDOW",
        "first_event_candles": first_event[0] if first_event else None,
        "first_candle_close_negative_net": first_close_negative_net,
        "first_candle_close_negative_gross": first_close_negative_gross,
        "first_candle_low_below_fill": first_low_below_entry,
        "close_net_pnl_candles": close_net_pnls,
    }


def _mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def _median(values: list[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    middle = len(ordered) // 2
    return (
        ordered[middle] if len(ordered) % 2
        else (ordered[middle - 1] + ordered[middle]) / 2.0
    )


def _horizon_aggregate(rows: list[dict[str, Any]], horizon: int) -> dict[str, Any]:
    complete = [
        row[f"h{horizon}"] for row in rows
        if row.get(f"h{horizon}") is not None
    ]
    maes = [float(item["mae_atr"]) for item in complete]
    mfes = [float(item["mfe_atr"]) for item in complete]
    recovered = [
        float(item["mae_before_first_net_recovery_atr"])
        for item in complete
        if item["mae_before_first_net_recovery_atr"] is not None
    ]
    first_profit_times = [
        int(item["first_net_positive_close_candles"])
        for item in complete if item["first_net_positive_close_candles"] is not None
    ]
    first_stop_times = [
        int(item["first_initial_stop_hit_candles"])
        for item in complete if item["first_initial_stop_hit_candles"] is not None
    ]
    first_events = Counter(item["first_event"] for item in complete)
    denominator = len(complete)
    first_negative = sum(bool(item["first_candle_close_negative_net"]) for item in complete)
    first_negative_gross = sum(bool(item["first_candle_close_negative_gross"]) for item in complete)
    first_low_below = sum(bool(item["first_candle_low_below_fill"]) for item in complete)
    recovery_count = sum(bool(item["recovered_to_net_profit_within_window"]) for item in complete)
    return {
        "horizon_candles": horizon,
        "complete_window_sample_count": denominator,
        "incomplete_or_truncated_window_count": len(rows) - denominator,
        "mae_atr_mean": _mean(maes),
        "mae_atr_median": _median(maes),
        "mae_atr_max": max(maes) if maes else None,
        "mfe_atr_mean": _mean(mfes),
        "mfe_atr_median": _median(mfes),
        "mfe_atr_max": max(mfes) if mfes else None,
        "pct_first_candle_close_negative_net": (
            first_negative / denominator * 100.0 if denominator else None
        ),
        "pct_first_candle_close_negative_gross": (
            first_negative_gross / denominator * 100.0 if denominator else None
        ),
        "pct_first_candle_low_below_fill": (
            first_low_below / denominator * 100.0 if denominator else None
        ),
        "recovered_to_net_profit_within_horizon_count": recovery_count,
        "pct_recovered_to_net_profit_within_horizon": (
            recovery_count / denominator * 100.0 if denominator else None
        ),
        "mae_before_first_net_recovery_atr_mean": _mean(recovered),
        "mae_before_first_net_recovery_atr_median": _median(recovered),
        "mae_before_first_net_recovery_atr_max": max(recovered) if recovered else None,
        "net_profit_close_event_count": len(first_profit_times),
        "initial_stop_event_count": len(first_stop_times),
        "time_to_net_profit_close_candles_mean": _mean([float(v) for v in first_profit_times]),
        "time_to_net_profit_close_candles_median": _median([float(v) for v in first_profit_times]),
        "time_to_initial_stop_candles_mean": _mean([float(v) for v in first_stop_times]),
        "time_to_initial_stop_candles_median": _median([float(v) for v in first_stop_times]),
        "first_event_counts": dict(first_events),
    }


def analyze_guarded_mae_mfe(
    candles: list[list[Any]],
    interval: str,
    fee_rate: float = DEFAULT_FEE_PER_SIDE,
    slippage: float = DEFAULT_SLIPPAGE_PER_SIDE,
    notional: float = FIXED_NOTIONAL_USD,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Run the frozen GUARDED signal on continuous segments; do not bridge timestamp gaps."""
    if interval not in INTERVALS:
        raise ValueError(interval)
    gaps, segments = _gap_report(candles, interval)
    telemetry_rows: list[dict[str, Any]] = []
    segment_reports: list[dict[str, Any]] = []
    for segment_number, (start, end) in enumerate(segments, start=1):
        segment = candles[start:end]
        if len(segment) <= MIN_WARMUP_BARS + 1:
            segment_reports.append({
                "segment": segment_number,
                "candles": len(segment),
                "eligible_signal_bars": 0,
                "status": "TOO_SHORT_FOR_WARMUP",
            })
            continue
        indicators = _indicators(segment)
        signals = 0
        for index in range(MIN_WARMUP_BARS, len(segment) - 1):
            plan = guarded_signal_at(segment, indicators, index)
            if plan is None:
                continue
            signals += 1
            entry_bar = index + 1
            entry_open = float(segment[entry_bar][1])
            entry_price = entry_open * (1.0 + slippage)
            atr = float(plan["atr"])
            if atr <= 0.0:
                continue
            post_entry = segment[entry_bar:]
            row: dict[str, Any] = {
                "dataset_interval": interval,
                "segment": segment_number,
                "signal_time_utc": _iso_ms(int(segment[index][0])),
                "entry_time_utc": _iso_ms(int(segment[entry_bar][0])),
                "signal_close": float(segment[index][4]),
                "entry_open": entry_open,
                "entry_fill_including_slippage": entry_price,
                "signal_atr": atr,
                "reference_stop": float(plan["stop"]),
                "reference_target": float(plan["target"]),
                "setup_type": plan.get("setup_type"),
                "guarded_strategy": STRATEGY_ID,
            }
            for horizon in TELEMETRY_HORIZONS:
                row[f"h{horizon}"] = _trade_window_metrics(
                    post_entry,
                    entry_price=entry_price,
                    atr=atr,
                    stop_price=float(plan["stop"]),
                    target_price=float(plan["target"]),
                    notional=notional,
                    fee_rate=fee_rate,
                    slippage=slippage,
                    horizon=horizon,
                )
            telemetry_rows.append(row)
        segment_reports.append({
            "segment": segment_number,
            "start_utc": _iso_ms(int(segment[0][0])),
            "end_utc": _iso_ms(int(segment[-1][0])),
            "candles": len(segment),
            "warmup_bars_required": MIN_WARMUP_BARS,
            "eligible_signal_bars": max(0, len(segment) - MIN_WARMUP_BARS - 1),
            "guarded_signals": signals,
            "indicators_reinitialized": True,
            "trade_state_carried_from_previous_segment": False,
        })

    summary = {
        "entry_strategy": STRATEGY_ID,
        "interval": interval,
        "signal_count": len(telemetry_rows),
        "warmup_bars_per_continuous_segment": MIN_WARMUP_BARS,
        "fixed_trade_notional_for_net_marking_usd": notional,
        "commission_per_side": fee_rate,
        "slippage_per_side": slippage,
        "modeled_round_trip_cost_bps": (2.0 * fee_rate + 2.0 * slippage) * 10_000.0,
        "breakeven_or_stop_not_changed": True,
        "horizons": {
            str(horizon): _horizon_aggregate(telemetry_rows, horizon)
            for horizon in TELEMETRY_HORIZONS
        },
        "data_gap_count": len(gaps),
        "gaps": gaps,
        "continuous_segments": segment_reports,
        "methodology": {
            "entry": "GUARDED signal on a closed candle; entry fill is next candle open plus modeled entry slippage.",
            "mae": "max(0, (entry fill - minimum low in post-entry window) / signal ATR).",
            "mfe": "max(0, (maximum high in post-entry window - entry fill) / signal ATR).",
            "net_profit_close": "Close-to-market marked after exit-side slippage and both modeled commission sides; net P&L must be strictly positive.",
            "stop_event": "First post-entry candle whose low touches the unchanged GUARDED signal stop.",
            "mae_before_recovery": "Lowest low from entry through the first close with modeled net P&L > 0, divided by signal ATR; absent where no net recovery occurs in that horizon.",
            "first_candle_negative": "Reported both as close below fill and net mark-to-market <= 0 after modeled costs.",
            "first_candle_low_below_fill_caution": "This is mechanically expected in many/all long entries because the fill is next-bar open plus positive slippage and the bar low is at or below its open; do not treat this percentage alone as proof of late entries.",
            "truncated_windows": "If fewer than 1/3/6/12 candles remain before the series end or a data gap, that horizon is excluded from its aggregate and counted as incomplete.",
            "overlapping_signals": "Signals are independent telemetry observations, not combined into a portfolio backtest.",
        },
    }
    return summary, telemetry_rows


def _write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not rows:
        path.write_text("no_rows\n", encoding="utf-8")
        return

    # Flatten nested horizon metrics before computing fieldnames; otherwise
    # DictWriter rejects the generated h1_*, h3_*, h6_* and h12_* columns.
    flattened_rows: list[dict[str, Any]] = []
    for row in rows:
        flattened: dict[str, Any] = {}
        for key, value in row.items():
            if isinstance(value, dict):
                for sub_key, sub_value in value.items():
                    flattened[f"{key}_{sub_key}"] = (
                        json.dumps(sub_value, separators=(",", ":"))
                        if isinstance(sub_value, (list, dict)) else sub_value
                    )
            else:
                flattened[key] = value
        flattened_rows.append(flattened)

    fields = sorted({key for row in flattened_rows for key in row})
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(flattened_rows)


def run_delivery(
    out_dir: Path,
    binance_us_days: int = BINANCE_US_LOOKBACK_DAYS,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    now_utc = now_utc or datetime.now(timezone.utc)
    out_dir.mkdir(parents=True, exist_ok=True)
    report: dict[str, Any] = {
        "generated_at_utc": now_utc.isoformat(),
        "delivery": "PR #75 Deliveries 1 + 2 — verified market data, GUARDED/A-B signal telemetry, common controls and native exits", 
        "governance": {
            "scope": "Research-only data integrity, MAE/MFE, Family A/B common-geometry controls and native exits; no live execution changes.", 
            "live_trader_modified": False,
            "live_trading_authorized": False,
            "orders_submitted": False,
            "datasets_concatenated": False,
            "policy": "NO_IMPUTATION",
        },
        "fixed_cost_assumptions": {
            "commission_per_side": DEFAULT_FEE_PER_SIDE,
            "slippage_per_side": DEFAULT_SLIPPAGE_PER_SIDE,
            "round_trip_bps": 14.0,
            "fixed_notional_usd_for_net_marking": FIXED_NOTIONAL_USD,
        },
        "datasets": {},
    }
    archive_manifest: list[dict[str, Any]] = []
    all_ok = True

    for interval in INTERVALS:
        vision_key = f"binance_vision_BTCUSDT_{interval}"
        try:
            vision_candles, integrity, manifest = fetch_binance_vision_dataset(interval, now_utc)
            archive_manifest.extend(manifest)
            telemetry, trade_rows = analyze_guarded_mae_mfe(vision_candles, interval)
            status = integrity["dataset_status"]
            report["datasets"][vision_key] = {
                "dataset_integrity": integrity,
                "guarded_mae_mfe": telemetry,
                "dataset_status": status,
            }
            _write_csv(out_dir / f"{vision_key}_guarded_mae_mfe.csv", trade_rows)
            report["datasets"][vision_key]["family_ab_audit"] = run_family_audit(
                vision_candles, interval, vision_key, out_dir, dataset_status=status
            )
            if status != "COMPLETED":
                all_ok = False
        except Exception as exc:
            report["datasets"][vision_key] = {
                "dataset_status": "FETCH_OR_ANALYSIS_FAILED",
                "error": f"{type(exc).__name__}: {exc}",
                "live_trading_authorized": False,
            }
            all_ok = False

    for interval in INTERVALS:
        us_key = f"binance_us_BTCUSD_{interval}"
        try:
            us_candles, integrity = fetch_binance_us_dataset(
                interval, lookback_days=binance_us_days, now_utc=now_utc
            )
            telemetry, trade_rows = analyze_guarded_mae_mfe(us_candles, interval)
            report["datasets"][us_key] = {
                "dataset_integrity": integrity,
                "guarded_mae_mfe": telemetry,
                "dataset_status": integrity["dataset_status"],
            }
            _write_csv(out_dir / f"{us_key}_guarded_mae_mfe.csv", trade_rows)
            report["datasets"][us_key]["family_ab_audit"] = run_family_audit(
                us_candles, interval, us_key, out_dir,
                dataset_status=integrity["dataset_status"],
            )
            if integrity["dataset_status"] != "COMPLETED":
                all_ok = False
        except Exception as exc:
            report["datasets"][us_key] = {
                "dataset_status": "FETCH_OR_ANALYSIS_FAILED",
                "error": f"{type(exc).__name__}: {exc}",
                "live_trading_authorized": False,
            }
            all_ok = False

    report["archive_manifest_csv"] = "binance_vision_archive_manifest.csv"
    report["overall_status"] = "COMPLETED" if all_ok else "PARTIAL_OR_FAILED_REQUIRES_REVIEW"
    report_path = out_dir / "pr75-delivery2-summary.json"
    report_path.write_text(json.dumps(report, indent=2, allow_nan=False), encoding="utf-8")
    _write_csv(out_dir / "binance_vision_archive_manifest.csv", archive_manifest)
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="PR #75 Deliveries 1+2 — integrity, A/B families, MAE/MFE and walk-forward.")
    parser.add_argument("--out", default="pr75-audit-artifacts")
    parser.add_argument("--binance-us-days", type=int, default=BINANCE_US_LOOKBACK_DAYS)
    args = parser.parse_args()
    if args.binance_us_days <= 0:
        parser.error("--binance-us-days deve ser positivo.")
    report = run_delivery(Path(args.out), binance_us_days=args.binance_us_days)
    print(json.dumps({
        "overall_status": report["overall_status"],
        "datasets": {
            name: {
                "status": result.get("dataset_status"),
                "candles": result.get("dataset_integrity", {}).get("candles_after_deduplication"),
                "signals": result.get("guarded_mae_mfe", {}).get("signal_count"),
            }
            for name, result in report["datasets"].items()
        },
        "report": str(Path(args.out) / "pr75-delivery2-summary.json"),
    }, indent=2))
    if report["overall_status"] != "COMPLETED":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
