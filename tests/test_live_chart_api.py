import unittest
from decimal import Decimal
from unittest.mock import MagicMock, patch

import main


class LiveChartEndpointTests(unittest.TestCase):
    def test_chart_returns_live_binanceus_candles_and_only_strategy_position_levels(self):
        class FakeApi:
            def klines(self, interval, limit):
                self.interval = interval
                self.limit = limit
                return [
                    [1_700_000_000_000, 100.0, 102.0, 99.0, 101.0, 12.5],
                    [1_700_000_060_000, 101.0, 103.0, 100.0, 102.0, 14.0],
                ]

            def ticker_price(self):
                return Decimal("102.5")

        position = {
            "strategy_id": "BTC_1M_SPOT_BLUE_MIDLINE_15",
            "entry": 100.0,
            "stop": 99.5,
            "target": 101.0,
            "breakeven_active": True,
            "opened_at": "2026-12-13T00:00:00+00:00",
            "protection": "CONFIRMED",
            "qty": 0.001,  # must not be returned by the public chart endpoint
        }
        state = {"position": position, "last_signal": "IN_POSITION"}

        with patch.object(main, "BinanceUS", return_value=FakeApi()), patch(
            "live_trader.init_db", return_value=MagicMock()
        ), patch("live_trader.load_state", return_value=state), patch.object(
            main.time, "time", return_value=1_700_000_070.0
        ):
            result = main.api_chart()

        self.assertEqual(result["symbol"], "BTCUSD")
        self.assertEqual(result["venue"], "Binance.US")
        self.assertEqual(result["interval"], "1m")
        self.assertEqual(result["current_price"], 102.5)
        self.assertEqual(len(result["bars"]), 2)
        self.assertEqual(result["bars"][0]["open"], 100.0)
        self.assertTrue(result["bars"][0]["closed"])
        self.assertFalse(result["bars"][1]["closed"])
        self.assertTrue(result["position"]["breakeven_active"])
        self.assertEqual(result["position"]["stop"], 99.5)
        self.assertNotIn("qty", result["position"])
        self.assertIn("strategy_signal", result)
        self.assertEqual(result["strategy_signal"]["signal"], "HOLD")
        self.assertIn("activity", result)

    def test_chart_does_not_expose_position_for_another_strategy(self):
        class FakeApi:
            def klines(self, interval, limit):
                return []

            def ticker_price(self):
                return Decimal("100")

        with patch.object(main, "BinanceUS", return_value=FakeApi()), patch(
            "live_trader.init_db", return_value=MagicMock()
        ), patch(
            "live_trader.load_state",
            return_value={"position": {"strategy_id": "OTHER", "entry": 100}},
        ):
            result = main.api_chart()

        self.assertIsNone(result["position"])

    def test_chart_activity_includes_buy_sell_and_nested_pine_protection_levels(self):
        con = MagicMock()
        event_rows = [
            (
                "2026-12-13T01:00:00+00:00",
                "PINE_SCALPING_CANDIDATE",
                '{"signal":"BUY","close":100.0,"bar_open_time_ms":1797123600000,"plan":{"initial_stop":99.5,"take_profit":101.0,"breakeven_trigger_price":100.5},"reason":"BUY confirmado"}',
            ),
            (
                "2026-12-13T01:01:00+00:00",
                "LIVE_BUY_PROTECTED",
                '{"price":100.1,"stop":99.5,"target":101.0}',
            ),
            (
                "2026-12-13T01:02:00+00:00",
                "LIVE_SELL",
                '{"price":101.0,"entry_price":100.1,"stop":99.5,"target":101.0,"reason":"OCO exit"}',
            ),
        ]
        con.execute.return_value.fetchall.side_effect = [event_rows, []]
        events = main.chart_activity(con)
        buy_signal = next(x for x in events if x["kind"] == "PINE_SCALPING_CANDIDATE")
        entry = next(x for x in events if x["kind"] == "LIVE_BUY_PROTECTED")
        exit_event = next(x for x in events if x["kind"] == "LIVE_SELL")
        self.assertEqual(buy_signal["marker"], "BUY_SIGNAL")
        self.assertEqual(buy_signal["stop"], 99.5)
        self.assertEqual(buy_signal["target"], 101.0)
        self.assertEqual(buy_signal["breakeven"], 100.5)
        self.assertEqual(entry["marker"], "ENTRY")
        self.assertEqual(exit_event["marker"], "EXIT")
        self.assertEqual(exit_event["entry_price"], 100.1)



if __name__ == "__main__":
    unittest.main()
