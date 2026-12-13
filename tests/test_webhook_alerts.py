import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from webhook_alerts import (
    WebhookAuthenticationError,
    WebhookConfigurationError,
    persist_alert,
    validate_webhook_payload,
)


class TradingViewWebhookValidationTests(unittest.TestCase):
    def setUp(self):
        self.secret = "test-webhook-secret-that-is-long-enough"
        self.now = 1_700_000_120.0
        self.payload = {
            "secret": self.secret,
            "action": "buy",
            "ticker": "BINANCEUS:BTCUSD",
            "price": 42000.25,
            "bar_time_ms": 1_700_000_000_000,
            "event_id": "BINANCEUS:BTCUSD-BUY-1700000000000",
        }

    def test_valid_buy_is_normalized_and_secret_is_not_persisted(self):
        with patch.dict(os.environ, {"WEBHOOK_SECRET": self.secret}):
            alert = validate_webhook_payload(self.payload, now=self.now)

        self.assertEqual(alert["action"], "buy")
        self.assertEqual(alert["symbol"], "BTCUSD")
        self.assertEqual(alert["status"], "PENDING")
        self.assertNotIn(self.secret, alert["payload"])
        self.assertEqual(json.loads(alert["payload"])["action"], "buy")

    def test_missing_or_short_configured_secret_fails_closed(self):
        with patch.dict(os.environ, {"WEBHOOK_SECRET": "short"}, clear=False):
            with self.assertRaises(WebhookConfigurationError):
                validate_webhook_payload(self.payload, now=self.now)

    def test_invalid_secret_is_rejected(self):
        payload = dict(self.payload, secret="wrong-secret")
        with patch.dict(os.environ, {"WEBHOOK_SECRET": self.secret}):
            with self.assertRaises(WebhookAuthenticationError):
                validate_webhook_payload(payload, now=self.now)

    def test_usdt_pair_is_rejected_for_binance_us_btcusd_worker(self):
        payload = dict(self.payload, ticker="BINANCEUS:BTCUSDT")
        with patch.dict(os.environ, {"WEBHOOK_SECRET": self.secret}):
            with self.assertRaisesRegex(ValueError, "BTCUSD"):
                validate_webhook_payload(payload, now=self.now)

    def test_stale_alert_is_rejected(self):
        with patch.dict(os.environ, {"WEBHOOK_SECRET": self.secret}):
            with self.assertRaisesRegex(ValueError, "expirado"):
                validate_webhook_payload(self.payload, now=self.now + 500)

    def test_sell_is_recorded_for_oco_audit_not_market_sold(self):
        payload = dict(self.payload, action="sell")
        with patch.dict(os.environ, {"WEBHOOK_SECRET": self.secret}):
            alert = validate_webhook_payload(payload, now=self.now)
        self.assertEqual(alert["status"], "IGNORED_OCO_MANAGED")
        self.assertIn("nenhuma venda avulsa", alert["result"].lower())

    def test_persistence_is_idempotent_and_keeps_secret_out(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = Path(temp_dir) / "alerts.sqlite3"
            with patch.dict(os.environ, {"WEBHOOK_SECRET": self.secret}):
                alert = validate_webhook_payload(self.payload, now=self.now)

            first = persist_alert(db_path, alert)
            second = persist_alert(db_path, alert)
            self.assertEqual(first, (True, "PENDING"))
            self.assertEqual(second, (False, "PENDING"))

            connection = sqlite3.connect(db_path)
            try:
                row = connection.execute(
                    "SELECT status, payload FROM tradingview_alerts WHERE event_id=?",
                    (alert["event_id"],),
                ).fetchone()
            finally:
                connection.close()
            self.assertEqual(row[0], "PENDING")
            self.assertNotIn(self.secret, row[1])


if __name__ == "__main__":
    unittest.main()
