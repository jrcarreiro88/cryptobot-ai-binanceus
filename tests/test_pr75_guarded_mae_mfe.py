from __future__ import annotations

import csv
import hashlib
import io
import tempfile
import unittest
from pathlib import Path
import zipfile
from datetime import datetime, timezone
from unittest.mock import patch

from pr75_guarded_mae_mfe import (
    CUTOFF_MS,
    INTERVALS,
    _deduplicate_and_sort,
    _gap_report,
    _trade_window_metrics,
    fetch_verified_vision_archive,
    _write_csv,
    normalize_spot_timestamp,
    _vision_month_daily_plan,
)


def make_zip(csv_text: str) -> bytes:
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("BTCUSDT-1h-2021-01.csv", csv_text)
    return stream.getvalue()



class VisionArchivePlanTests(unittest.TestCase):
    def test_current_month_plan_probes_through_yesterday(self):
        now = datetime(2026, 12, 13, 3, 0, tzinfo=timezone.utc)
        monthly, daily = _vision_month_daily_plan(now)
        self.assertEqual(monthly[0].isoformat(), "2021-01-01")
        self.assertEqual(monthly[-1].isoformat(), "2026-11-01")
        self.assertEqual(daily[0].isoformat(), "2026-12-01")
        self.assertEqual(daily[-1].isoformat(), "2026-12-12")

class TimestampNormalizationTests(unittest.TestCase):
    def test_milliseconds_before_2025(self):
        value = 1609459200000
        self.assertEqual(normalize_spot_timestamp(value), value)
        self.assertEqual(len(str(value)), 13)

    def test_microseconds_from_2025_are_normalized_to_milliseconds(self):
        raw_us = CUTOFF_MS * 1000
        self.assertEqual(normalize_spot_timestamp(raw_us), CUTOFF_MS)
        self.assertEqual(len(str(raw_us)), 16)

    def test_rejects_milliseconds_after_the_cutover(self):
        with self.assertRaises(ValueError):
            normalize_spot_timestamp(CUTOFF_MS)


class ArchiveIntegrityTests(unittest.TestCase):
    def test_archive_checksum_is_verified_before_extraction(self):
        csv_text = (
            "1609459200000,29000,29100,28900,29050,10,"
            "1609462799999,100,3,2,50,0\n"
        )
        payload = make_zip(csv_text)
        digest = hashlib.sha256(payload).hexdigest().encode()
        responses = {
            "https://data.binance.vision/data/spot/monthly/klines/BTCUSDT/1h/BTCUSDT-1h-2021-01.zip": payload,
            "https://data.binance.vision/data/spot/monthly/klines/BTCUSDT/1h/BTCUSDT-1h-2021-01.zip.CHECKSUM": digest + b"  BTCUSDT-1h-2021-01.zip\n",
        }

        class Response:
            status_code = 200
            def __init__(self, content):
                self.content = content
            def raise_for_status(self):
                return None

        with patch("pr75_guarded_mae_mfe.requests.get", side_effect=lambda url, **kwargs: Response(responses[url])):
            rows, manifest = fetch_verified_vision_archive("1h", "monthly", "2021-01")

        self.assertEqual(len(rows), 1)
        self.assertTrue(manifest["checksum_validated"])
        self.assertEqual(manifest["actual_sha256"], hashlib.sha256(payload).hexdigest())

    def test_checksum_mismatch_fails_closed(self):
        payload = make_zip("1609459200000,1,2,0,1,3,1609462799999,1,1,1,1,0\n")
        responses = [payload, b"0" * 64 + b" file.zip"]
        class Response:
            status_code = 200
            def __init__(self, content):
                self.content = content
            def raise_for_status(self):
                return None
        with patch("pr75_guarded_mae_mfe.requests.get", side_effect=[
            Response(responses[0]), Response(responses[1])
        ]):
            with self.assertRaises(Exception):
                fetch_verified_vision_archive("1h", "monthly", "2021-01")


class ContinuityTests(unittest.TestCase):
    def test_duplicates_are_removed_and_out_of_order_rows_reported(self):
        a = [0, 1.0, 2.0, 0.5, 1.5, 3.0]
        b = [INTERVALS["1h"], 1.5, 2.5, 1.0, 2.0, 4.0]
        ordered, report = _deduplicate_and_sort([b, a, a.copy()])
        self.assertEqual(len(ordered), 2)
        self.assertEqual(report["duplicate_rows_removed"], 1)
        self.assertEqual(report["out_of_order_rows_in_ingestion_sequence"], 1)
        self.assertTrue(report["monotonic_after_sort_and_deduplication"])

    def test_gap_splits_continuous_segments_without_imputation(self):
        interval = INTERVALS["1h"]
        candles = [
            [0, 100, 101, 99, 100, 1],
            [interval, 100, 101, 99, 100, 1],
            [3 * interval, 100, 101, 99, 100, 1],
        ]
        gaps, segments = _gap_report(candles, "1h")
        self.assertEqual(len(gaps), 1)
        self.assertEqual(gaps[0]["estimated_missing_candles"], 1)
        self.assertEqual(segments, [(0, 2), (2, 3)])
        self.assertEqual(len(candles), 3)


class MAEMFETelemetryTests(unittest.TestCase):
    def test_mae_mfe_and_time_to_profit_or_stop_are_calculated(self):
        interval = INTERVALS["1h"]
        post = [
            [interval, 100, 101, 98, 99, 1],
            [2 * interval, 99, 103, 99, 102, 1],
            [3 * interval, 102, 104, 101, 103, 1],
        ]
        result = _trade_window_metrics(
            post,
            entry_price=100,
            atr=2,
            stop_price=99,
            target_price=102,
            notional=19,
            fee_rate=0.0,
            slippage=0.0,
            horizon=3,
        )
        self.assertEqual(result["mae_atr"], 1.0)
        self.assertEqual(result["mfe_atr"], 2.0)
        # The initial stop is touched before the later positive close, so the
        # diagnostic resolves conservatively as stopped, not recovered.
        self.assertFalse(result["recovered_to_net_profit_within_window"])
        self.assertIsNone(result["first_net_positive_close_candles"])
        self.assertEqual(result["first_initial_stop_hit_candles"], 1)
        self.assertEqual(result["first_event"], "INITIAL_STOP")
        self.assertTrue(result["first_candle_close_negative_net"])
        self.assertIsNone(result["mae_before_first_net_recovery_atr"])

    def test_truncated_horizon_is_not_fabricated(self):
        result = _trade_window_metrics(
            [[INTERVALS["1h"], 100, 101, 99, 100, 1]],
            entry_price=100, atr=1, stop_price=99, target_price=101,
            notional=19, fee_rate=0.0002, slippage=0.0005, horizon=3,
        )
        self.assertIsNone(result)

    def test_same_candle_stop_and_positive_close_resolves_stop_first(self):
        interval = INTERVALS["1h"]
        post = [
            [interval, 100, 103, 98, 102, 1],
        ]
        result = _trade_window_metrics(
            post,
            entry_price=100,
            atr=1,
            stop_price=99,
            target_price=102,
            notional=19,
            fee_rate=0.0,
            slippage=0.0,
            horizon=1,
        )
        self.assertEqual(result["first_event"], "INITIAL_STOP")
        self.assertFalse(result["recovered_to_net_profit_within_window"])
        self.assertIsNone(result["mae_before_first_net_recovery_atr"])

    def test_mae_before_recovery_is_reported_when_recovery_precedes_stop(self):
        interval = INTERVALS["1h"]
        post = [
            [interval, 100, 101, 98, 99, 1],
            [2 * interval, 99, 103, 99, 102, 1],
            [3 * interval, 102, 104, 101, 103, 1],
        ]
        result = _trade_window_metrics(
            post,
            entry_price=100,
            atr=2,
            stop_price=97,
            target_price=102,
            notional=19,
            fee_rate=0.0,
            slippage=0.0,
            horizon=3,
        )
        self.assertTrue(result["recovered_to_net_profit_within_window"])
        self.assertEqual(result["first_net_positive_close_candles"], 2)
        self.assertEqual(result["first_event"], "NET_PROFIT_CLOSE")
        self.assertAlmostEqual(result["mae_before_first_net_recovery_atr"], 1.0)



class CSVArtifactTests(unittest.TestCase):
    def test_nested_horizon_metrics_are_flattened_before_fieldnames(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "telemetry.csv"
            _write_csv(output, [{
                "dataset_interval": "1h",
                "h1": {"mae_atr": 0.5, "mfe_atr": 1.2, "flags": ["x", "y"]},
            }])
            with output.open(newline="", encoding="utf-8") as handle:
                row = next(csv.DictReader(handle))
            self.assertEqual(row["h1_mae_atr"], "0.5")
            self.assertEqual(row["h1_mfe_atr"], "1.2")
            self.assertEqual(row["h1_flags"], '["x","y"]')

if __name__ == "__main__":
    unittest.main()
