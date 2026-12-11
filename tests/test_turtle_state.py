import os
import sqlite3
import tempfile
import unittest
from state import StateStore


class StateStoreTests(unittest.TestCase):
    def test_live_mode_refuses_missing_state(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "state.sqlite3")
            with self.assertRaises(RuntimeError):
                StateStore(path, allow_initialize=False)

    def test_live_mode_refuses_empty_existing_database(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "state.sqlite3")
            sqlite3.connect(path).close()
            with self.assertRaises(RuntimeError):
                StateStore(path, allow_initialize=False)

    def test_state_round_trip(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "state.sqlite3")
            store = StateStore(path)
            state = store.load()
            state["last_s1_breakout_winner"] = True
            state["paper_usd"] = 900.0
            store.save(state)
            self.assertTrue(store.load()["last_s1_breakout_winner"])
            self.assertEqual(store.load()["paper_usd"], 900.0)

    def test_new_state_has_persistent_paper_wallet_and_filter(self):
        with tempfile.TemporaryDirectory() as directory:
            state = StateStore(os.path.join(directory, "state.sqlite3")).load()
            self.assertEqual(state["paper_usd"], 1000.0)
            self.assertEqual(state["paper_btc"], 0.0)
            self.assertEqual(state["s1_filter_version"], 0)


if __name__ == "__main__":
    unittest.main()
