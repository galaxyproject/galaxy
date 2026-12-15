import threading
import time

from galaxy.util.monitors import Monitors


class CountingMonitor(Monitors):
    def __init__(self, sleep_amount: float) -> None:
        self.sleep_amount = sleep_amount
        self.iteration_times: list[float] = []
        self.woken: list[bool] = []
        self._init_monitor_thread(name="CountingMonitor", target=self._monitor, start=True)

    def _monitor(self) -> None:
        while self.monitor_running:
            self.iteration_times.append(time.monotonic())
            self.woken.append(self._monitor_sleep(self.sleep_amount))


def test_wake_starts_next_iteration_before_sleep_ends() -> None:
    monitor = CountingMonitor(sleep_amount=30)
    try:
        time.sleep(0.2)
        assert len(monitor.iteration_times) == 1
        woken_at = time.monotonic()
        monitor.wake_monitor()
        deadline = woken_at + 10
        while len(monitor.iteration_times) < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert len(monitor.iteration_times) == 2
        assert monitor.woken == [True]
    finally:
        monitor.shutdown_monitor()


def test_frequent_wakes_keep_a_tenth_of_the_sleep_between_iterations() -> None:
    monitor = CountingMonitor(sleep_amount=1)
    stop = threading.Event()

    def wake_constantly() -> None:
        while not stop.is_set():
            monitor.wake_monitor()
            time.sleep(0.001)

    waker = threading.Thread(target=wake_constantly)
    waker.start()
    try:
        time.sleep(1)
    finally:
        stop.set()
        waker.join()
        monitor.shutdown_monitor()
    intervals = [b - a for a, b in zip(monitor.iteration_times, monitor.iteration_times[1:])]
    assert len(intervals) >= 5
    assert min(intervals) >= 0.09
