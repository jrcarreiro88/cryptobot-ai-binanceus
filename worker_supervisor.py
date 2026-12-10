"""Resilient supervisor for the single live trading worker.

A failed worker is restarted with bounded exponential backoff. The supervisor
never edits trading state or submits exchange orders; the trading worker keeps
its existing pending-order and risk guards.
"""


def supervise_worker(
    worker_main,
    *,
    stop_event,
    should_stop=lambda: False,
    on_start=lambda restart_count: None,
    on_failure=lambda exc, restart_count, delay: None,
    backoff_base=5,
    backoff_max=60,
):
    restart_count = 0
    while not stop_event.is_set() and not should_stop():
        on_start(restart_count)
        try:
            worker_main()
            if stop_event.is_set() or should_stop():
                break
            raise RuntimeError("Trading worker returned unexpectedly while service was active.")
        except Exception as exc:
            if stop_event.is_set() or should_stop():
                break
            restart_count += 1
            delay = min(backoff_max, backoff_base * (2 ** min(restart_count - 1, 10)))
            on_failure(exc, restart_count, delay)
            if stop_event.wait(delay):
                break
    return restart_count
