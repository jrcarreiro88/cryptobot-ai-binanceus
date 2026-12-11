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
            state["skip_next_s1"] = True
            store.save(state)
            self.assertTrue(store.load()["skip_next_s1"])

if __name__ == "__main__":
    unittest.main()
