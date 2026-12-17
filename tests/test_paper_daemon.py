import unittest
from unittest.mock import Mock, patch

from paper_daemon import fetch_closed_klines


class PaperDaemonMarketDataTests(unittest.TestCase):
    def test_only_completed_candles_are_returned(self):
        response = Mock()
        response.json.return_value = [
            [0, "100", "102", "99", "101", "10", 299999],
            [300000, "101", "103", "100", "102", "11", 599999],
            [600000, "102", "104", "101", "103", "12", 899999],
        ]
        with patch("paper_daemon.requests.get", return_value=response) as get:
            result = fetch_closed_klines(
                "5m", limit=3, now_ms=600000, base_url="https://api.binance.us"
            )

        self.assertEqual([row[0] for row in result], [0, 300000])
        self.assertEqual(result[0], [0, "100", "102", "99", "101", "10"])
        self.assertEqual(get.call_args.args[0], "https://api.binance.us/api/v3/klines")
        self.assertEqual(get.call_args.kwargs["params"]["symbol"], "BTCUSD")
        self.assertEqual(get.call_args.kwargs["params"]["interval"], "5m")
        self.assertNotIn("headers", get.call_args.kwargs)

    def test_supported_timeframes_have_known_close_durations(self):
        from paper_daemon import INTERVAL_MS

        self.assertEqual(INTERVAL_MS["5m"], 300000)
        self.assertEqual(INTERVAL_MS["15m"], 900000)
        self.assertEqual(INTERVAL_MS["1d"], 86400000)

    def test_unknown_timeframe_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "interval"):
            fetch_closed_klines("1w", now_ms=1000000)


if __name__ == "__main__":
    unittest.main()
