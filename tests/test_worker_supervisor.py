import unittest

from worker_supervisor import supervise_worker


class FakeStopEvent:
    def __init__(self, stop_after_waits):
        self.stop_after_waits = stop_after_waits
        self.waits = []

    def is_set(self):
        return False

    def wait(self, delay):
        self.waits.append(delay)
        return len(self.waits) >= self.stop_after_waits


class WorkerSupervisorTests(unittest.TestCase):
    def test_restarts_failed_worker_with_bounded_exponential_backoff(self):
        stop_event = FakeStopEvent(stop_after_waits=3)
        failures = []
        starts = []
        attempts = []

        def worker():
            attempts.append(len(attempts) + 1)
            raise ConnectionError("temporary exchange outage")

        count = supervise_worker(
            worker,
            stop_event=stop_event,
            on_start=starts.append,
            on_failure=lambda exc, number, delay: failures.append((type(exc).__name__, number, delay)),
            backoff_base=5,
            backoff_max=12,
        )

        self.assertEqual(count, 3)
        self.assertEqual(attempts, [1, 2, 3])
        self.assertEqual(starts, [0, 1, 2])
        self.assertEqual([row[2] for row in failures], [5, 10, 12])
        self.assertEqual(stop_event.waits, [5, 10, 12])

    def test_does_not_restart_after_orderly_shutdown(self):
        stop_event = FakeStopEvent(stop_after_waits=1)
        calls = []

        def worker():
            calls.append("ran")

        count = supervise_worker(worker, stop_event=stop_event, should_stop=lambda: True)
        self.assertEqual(count, 0)
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
