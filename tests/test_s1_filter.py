import unittest
from datetime import date, datetime, time, timedelta, timezone

from s1_filter import advance_s1_signal, new_s1_signal, rebuild_s1_filter_state


class S1FilterTests(unittest.TestCase):
    def candles(self, count=56):
        start = date(2026, 1, 1)
        return [[int(datetime.combine(start + timedelta(days=i), time.min, tzinfo=timezone.utc).timestamp() * 1000),
                 95, 100, 90, 95, 1] for i in range(count)]

    def test_previous_breakout_wins_on_profitable_ten_day_exit(self):
        bars = self.candles()
        signal_day = date(2026, 1, 1) + timedelta(days=55)
        bars[55] = [bars[55][0], 100.02, 101, 99, 100.5, 1]
        for i in range(56, 66):
            bars.append([bars[-1][0] + 86_400_000, 105, 110, 102, 106, 1])
        bars.append([bars[-1][0] + 86_400_000, 106, 109, 101, 103, 1])
        signal = new_s1_signal(signal_day.isoformat(), 100.02, 10)
        active, result = advance_s1_signal(signal, bars, 103, 102, 110)
        self.assertIsNone(active)
        self.assertIs(result, True)

    def test_two_n_adverse_move_marks_breakout_as_loser(self):
        bars = self.candles()
        signal_day = date(2026, 1, 1) + timedelta(days=55)
        bars.append([bars[-1][0] + 86_400_000, 95, 99, 79, 85, 1])
        signal = new_s1_signal(signal_day.isoformat(), 100, 10)
        active, result = advance_s1_signal(signal, bars, 85, 90, 100)
        self.assertIsNone(active)
        self.assertIs(result, False)

    def test_pending_signal_does_not_get_marked_as_winner(self):
        bars = self.candles()
        signal = new_s1_signal("2026-02-25", 100, 10)
        active, result = advance_s1_signal(signal, bars, 105, 90, 110)
        self.assertIsNotNone(active)
        self.assertIsNone(result)

    def test_same_bar_stop_and_exit_is_conservatively_a_loser(self):
        bars = self.candles()
        signal_day = date(2026, 1, 1) + timedelta(days=55)
        for i in range(46, 56):
            bars[i][3] = 105
        bars.append([bars[-1][0] + 86_400_000, 106, 110, 79, 90, 1])
        signal = new_s1_signal(signal_day.isoformat(), 100, 10)
        active, result = advance_s1_signal(signal, bars, 90, 105, 110)
        self.assertIsNone(active)
        self.assertIs(result, False)

    def test_short_breakout_wins_and_affects_direction_independent_filter(self):
        bars = self.candles()
        signal_day = date(2026, 1, 1) + timedelta(days=55)
        for i in range(46, 56):
            bars[i][2] = 95
        bars.append([bars[-1][0] + 86_400_000, 94, 95, 90, 92, 1])
        signal = new_s1_signal(signal_day.isoformat(), 100, 10, "short")
        active, result = advance_s1_signal(signal, bars, 92, 90, 95)
        self.assertIsNone(active)
        self.assertIs(result, True)

    def test_short_breakout_two_n_adverse_move_is_a_loser(self):
        bars = self.candles()
        signal_day = date(2026, 1, 1) + timedelta(days=55)
        bars.append([bars[-1][0] + 86_400_000, 105, 121, 100, 115, 1])
        signal = new_s1_signal(signal_day.isoformat(), 100, 10, "short")
        active, result = advance_s1_signal(signal, bars, 115, 90, 100)
        self.assertIsNone(active)
        self.assertIs(result, False)

    def test_rebuild_reconstructs_latest_unresolved_s1_signal(self):
        bars = self.candles(60)
        bars[-1][2] = 101
        bars[-1][1] = 100.02
        rebuilt = rebuild_s1_filter_state(bars, 0.01)
        self.assertEqual(rebuilt["s1_filter_version"], 1)
        self.assertIsNotNone(rebuilt["s1_virtual_signal"])
        self.assertEqual(rebuilt["last_s1_signal_day"], "2026-03-01")

    def test_rebuild_tracks_short_breakouts_even_for_long_only_spot_worker(self):
        bars = self.candles(57)
        bars[56][1] = 89.99
        bars[56][3] = 89
        rebuilt = rebuild_s1_filter_state(bars, 0.01)
        self.assertEqual(rebuilt["s1_virtual_signal"]["direction"], "short")
        self.assertEqual(rebuilt["last_s1_signal_day"], "2026-02-26")

    def test_rebuild_tracks_a_skipped_signal_until_its_result(self):
        bars = self.candles(57)
        bars[56][2] = 101
        bars[56][1] = 100.02
        for i in range(10):
            bars.append([bars[-1][0] + 86_400_000, 105, 110, 102, 106, 1])
        bars.append([bars[-1][0] + 86_400_000, 106, 109, 101, 103, 1])
        rebuilt = rebuild_s1_filter_state(bars, 0.01)
        self.assertIsNone(rebuilt["s1_virtual_signal"])
        self.assertIs(rebuilt["last_s1_breakout_winner"], True)


if __name__ == "__main__":
    unittest.main()
