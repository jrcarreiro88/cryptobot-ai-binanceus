import random
import unittest

from btc_1m_pro import confirms_direction, evaluate


class BtcOneMinuteProTests(unittest.TestCase):
    def make_bullish_setup(self):
        rng = random.Random(1540)
        base = 1765000000000
        close = 100.0
        closes = []
        for _ in range(260):
            close += 0.025 + rng.uniform(-0.025, 0.025)
            closes.append(close)
        for _ in range(19):
            close += -0.025 + rng.uniform(-0.06, 0.035)
            closes.append(close)
        close += rng.uniform(0.20, 0.65)
        closes.append(close)
        rows = []
        for i, current in enumerate(closes):
            open_ = closes[i - 1] if i else current
            wick = 0.10 if i < 260 else 0.30
            rows.append([
                base + i * 60000,
                open_,
                max(open_, current) + wick * 0.5,
                min(open_, current) - wick * 0.5,
                current,
                180.0 if i == len(closes) - 1 else 100.0,
            ])
        return rows

    def test_bullish_signal_requires_all_filters(self):
        rows = self.make_bullish_setup()
        result = evaluate(rows, rows[-25:])
        self.assertEqual(result["signal"], "BUY")
        self.assertTrue(all(result["buy_checks"].values()))
        self.assertTrue(result["confirmed"])

    def test_bearish_signal_requires_all_filters(self):
        source = self.make_bullish_setup()
        rows = [
            [ts, 220 - open_, 220 - low, 220 - high, 220 - close, volume]
            for ts, open_, high, low, close, volume in source
        ]
        result = evaluate(rows, rows[-25:])
        self.assertEqual(result["signal"], "SELL")
        self.assertTrue(all(result["sell_checks"].values()))

    def test_pro_signal_must_match_trade_direction(self):
        self.assertTrue(confirms_direction("BUY", {"signal": "BUY"}))
        self.assertTrue(confirms_direction("SELL", {"signal": "SELL"}))
        self.assertFalse(confirms_direction("BUY", {"signal": "WAIT"}))
        self.assertFalse(confirms_direction("SELL", {"signal": "WAIT"}))
        self.assertFalse(confirms_direction("BUY", {"signal": "SELL"}))
        self.assertFalse(confirms_direction("BUY", None))
        self.assertFalse(confirms_direction("SELL", None))

    def test_missing_history_waits(self):
        result = evaluate(self.make_bullish_setup()[:219])
        self.assertEqual(result["signal"], "WAIT")
        self.assertFalse(result["ready"])

    def test_weak_volume_blocks_buy(self):
        rows = self.make_bullish_setup()
        rows[-1][5] = 100.0
        result = evaluate(rows, rows[-25:])
        self.assertEqual(result["signal"], "WAIT")
        self.assertFalse(result["buy_checks"]["volume_above_sma20_x_factor"])

    def test_sparse_recent_volume_blocks_buy(self):
        rows = self.make_bullish_setup()
        for row in rows[-20:-1]:
            row[5] = 0.0
        result = evaluate(rows, rows[-25:])
        self.assertEqual(result["signal"], "WAIT")
        self.assertFalse(result["buy_checks"]["at_least_3_traded_minutes_in_last_20"])
        self.assertEqual(result["active_volume_bars_20"], 1)

    def test_invalid_ohlc_is_rejected(self):
        rows = self.make_bullish_setup()
        rows[-1][2] = rows[-1][1] - 1
        with self.assertRaises(ValueError):
            evaluate(rows, rows[-25:])

    def test_duplicate_timestamps_are_rejected(self):
        rows = self.make_bullish_setup()
        rows[-1][0] = rows[-2][0]
        with self.assertRaises(ValueError):
            evaluate(rows, rows[-25:])


if __name__ == "__main__":
    unittest.main()
