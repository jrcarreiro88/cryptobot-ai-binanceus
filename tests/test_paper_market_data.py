import unittest
from unittest.mock import Mock

from paper_market_data import fetch_binanceus_btcusd_1m


class PaperMarketDataTests(unittest.TestCase):
    def test_fetches_paginated_public_klines_and_maps_completed_candles(self):
        start = 1_700_000_000_000
        end = start + 1440 * 60_000
        first = [
            [start + i * 60_000, "100", "101", "99", "100.5", "2"]
            for i in range(1000)
        ]
        second = [
            [start + i * 60_000, "101", "102", "100", "101.5", "3"]
            for i in range(1000, 1440)
        ]
        responses = []
        for payload in (first, second):
            response = Mock()
            response.json.return_value = payload
            response.raise_for_status.return_value = None
            responses.append(response)
        session = Mock()
        session.get.side_effect = responses

        rows = fetch_binanceus_btcusd_1m(
            days=1, end_time_ms=end, session=session, sleep_seconds=0,
        )
        self.assertEqual(len(rows), 1440)
        self.assertEqual(rows[0]["timestamp"], start)
        self.assertEqual(rows[-1]["timestamp"], end - 60_000)
        self.assertEqual(rows[0]["open"], 100.0)
        self.assertEqual(rows[-1]["volume"], 3.0)
        self.assertEqual(session.get.call_count, 2)
        self.assertIn("/api/v3/klines", session.get.call_args_list[0].args[0])
        self.assertEqual(session.get.call_args_list[0].kwargs["params"]["symbol"], "BTCUSD")

    def test_excludes_still_open_candle(self):
        start = 1_700_000_000_000
        end = start + 60_000
        response = Mock()
        response.json.return_value = [
            [start, "100", "101", "99", "100.5", "2"],
            [end, "100", "101", "99", "100.5", "2"],
        ]
        response.raise_for_status.return_value = None
        session = Mock()
        session.get.return_value = response
        rows = fetch_binanceus_btcusd_1m(
            days=1, end_time_ms=end, session=session, sleep_seconds=0,
        )
        self.assertEqual([item["timestamp"] for item in rows], [start])

    def test_rejects_invalid_days_and_end_time(self):
        for value in (True, 0, -1, 1.5, "1", 3651):
            with self.assertRaises(ValueError):
                fetch_binanceus_btcusd_1m(days=value, end_time_ms=1)
        for value in (True, 0, -1, 1.5, "100"):
            with self.assertRaises(ValueError):
                fetch_binanceus_btcusd_1m(days=1, end_time_ms=value)


if __name__ == "__main__":
    unittest.main()
