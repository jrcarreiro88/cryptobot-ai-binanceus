import unittest
from unittest.mock import Mock, patch

import main


class DashboardExchangeTests(unittest.TestCase):
    @patch.dict("os.environ", {
        "BINANCEUS_API_KEY": "test-key",
        "BINANCEUS_API_SECRET": "test-secret",
    }, clear=False)
    @patch("main.BinanceUS")
    def test_dashboard_client_uses_private_credentials_and_syncs_time(self, client):
        exchange = client.return_value

        result = main._dashboard_exchange()

        client.assert_called_once_with("test-key", "test-secret")
        exchange.sync_time.assert_called_once_with()
        self.assertIs(result, exchange)

    @patch.dict("os.environ", {
        "BINANCEUS_API_KEY": "",
        "BINANCEUS_API_SECRET": "",
    }, clear=False)
    @patch("main.BinanceUS")
    def test_dashboard_client_without_credentials_is_unauthenticated(self, client):
        result = main._dashboard_exchange()

        client.assert_called_once_with("", "")
        client.return_value.sync_time.assert_not_called()
        self.assertIs(result, client.return_value)


if __name__ == "__main__":
    unittest.main()
