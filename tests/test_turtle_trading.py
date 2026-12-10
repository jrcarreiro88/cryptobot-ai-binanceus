import unittest
from turtle_trading import calculate_n, evaluate, initial_state, on_price


def make_rows(count=70, last_close=None):
    rows = []
    base = 1_700_000_000_000
    for i in range(count):
        close = 100.0 + (i % 5) * 0.1
        rows.append([base + i * 86_400_000, close, close + 1.0, close - 1.0, close, 100])
    if last_close is not None:
        rows[-1][1] = last_close - 0.2
        rows[-1][2] = last_close + 0.5
        rows[-1][3] = last_close - 0.5
        rows[-1][4] = last_close
    return rows


class TurtleTests(unittest.TestCase):
    def test_migrates_previous_s1_profit_state(self):
        rows = make_rows(70)
        state = {"cash_usd": 25, "position": None, "last_s1_trade_profitable": True}
        next_state, _ = on_price(rows, state, 100.0, 25)
        self.assertTrue(next_state["last_s1_breakout_profitable"])

    def test_waits_for_warmup(self):
        self.assertFalse(evaluate(make_rows(10))["ready"])

    def test_n_is_positive_and_uses_true_range(self):
        self.assertGreater(calculate_n(make_rows(30)), 0)

    def test_compatibility_breakout_signal(self):
        rows = make_rows(30, 110)
        self.assertEqual(evaluate(rows)["signal"], "BUY")

    def test_rejects_invalid_ohlc(self):
        rows = make_rows()
        rows[-1][2] = rows[-1][1] - 1
        with self.assertRaises(ValueError):
            calculate_n(rows)

    def test_position_sizing_and_initial_two_n_stop(self):
        rows = make_rows(70)
        rows[-1][2] = 120
        state, intents = on_price(rows, initial_state(25), 120, 25)
        self.assertEqual(intents[0]["action"], "BUY")
        self.assertAlmostEqual(state["position"]["stop_price"], 120 - 2 * state["position"]["n"])
        self.assertLessEqual(intents[0]["notional_usd"], 5.0)

    def test_no_legacy_take_profit(self):
        rows = make_rows(70)
        rows[-1][2] = 120
        state, _ = on_price(rows, initial_state(25), 120, 25)
        entry = state["position"]["average_entry"]
        state, intents = on_price(rows, state, entry * 1.05, 25)
        self.assertNotEqual(intents[0]["action"], "SELL")

    def test_paper_exit_at_two_n_stop(self):
        rows = make_rows(70)
        rows[-1][2] = 120
        state, intents = on_price(rows, initial_state(25), 120, 25)
        stop = state["position"]["stop_price"]
        state, intents = on_price(rows, state, stop - 0.01, 25)
        self.assertEqual(intents[0]["action"], "SELL")
        self.assertIsNone(state["position"])


if __name__ == "__main__":
    unittest.main()
