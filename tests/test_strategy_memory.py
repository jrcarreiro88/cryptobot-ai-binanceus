import tempfile
import unittest
from pathlib import Path

from strategy_memory import StrategyMemory


class StrategyMemoryTests(unittest.TestCase):
    def test_decision_and_outcome_are_persisted(self):
        with tempfile.TemporaryDirectory() as directory:
            memory = StrategyMemory(str(Path(directory) / "memory.sqlite3"))
            decision_id = memory.record_decision("test", "UPTREND", "BUY", 70, "evidence")
            memory.record_outcome(decision_id, 1.25)
            stats = memory.stats("test", "UPTREND", min_samples=1)
            self.assertEqual(stats["samples"], 1)
            self.assertAlmostEqual(stats["mean_r"], 1.25)
            self.assertEqual(stats["win_rate"], 1.0)
            self.assertTrue(stats["eligible_for_adaptation"])

    def test_duplicate_outcome_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            memory = StrategyMemory(str(Path(directory) / "memory.sqlite3"))
            decision_id = memory.record_decision("test", "RANGE", "HOLD", 0)
            memory.record_outcome(decision_id, 0)
            with self.assertRaises(ValueError):
                memory.record_outcome(decision_id, 1)

    def test_no_sample_is_not_eligible(self):
        with tempfile.TemporaryDirectory() as directory:
            memory = StrategyMemory(str(Path(directory) / "memory.sqlite3"))
            stats = memory.stats("test", "RANGE", min_samples=10)
            self.assertEqual(stats["samples"], 0)
            self.assertFalse(stats["eligible_for_adaptation"])


if __name__ == "__main__":
    unittest.main()
