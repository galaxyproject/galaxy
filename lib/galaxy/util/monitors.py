import logging
import threading
import time

from .sleeper import Sleeper

log = logging.getLogger(__name__)

DEFAULT_MONITOR_THREAD_JOIN_TIMEOUT = 5
# A woken monitor starts its next iteration no sooner than this fraction of its sleep after
# the end of the previous one, so that it pauses between iterations however long they take,
# frequent wakes make it poll at most ten times as often as configured, and an admin who
# lengthens the sleep to spare the database still does.
WOKEN_MONITOR_MINIMUM_SLEEP_FRACTION = 0.1


class Monitors:
    def _init_monitor_thread(self, name, target_name=None, target=None, start=False, config=None):
        self.monitor_join_sleep = getattr(config, "monitor_thread_join_timeout", DEFAULT_MONITOR_THREAD_JOIN_TIMEOUT)
        self.monitor_join = self.monitor_join_sleep > 0
        self.monitor_running = True

        if target is not None:
            assert target_name is None
            monitor_func = target
        else:
            target_name = target_name or "monitor"
            monitor_func = getattr(self, target_name)
        self.sleeper = Sleeper()
        self._monitor_stopping = threading.Event()
        self.monitor_thread = threading.Thread(name=name, target=monitor_func)
        self.monitor_thread.daemon = True
        self._start = start
        self.start_monitoring()

    def _init_noop_monitor(self):
        self.sleeper = None
        self._monitor_stopping = threading.Event()
        self.monitor_join = False

    def start_monitoring(self):
        if self._start:
            self.monitor_thread.start()

    def stop_monitoring(self):
        self.monitor_running = False
        self._monitor_stopping.set()

    def _monitor_sleep(self, sleep_amount) -> bool:
        """Sleep until the next iteration and return whether a wake started it early."""
        minimum_sleep = sleep_amount * WOKEN_MONITOR_MINIMUM_SLEEP_FRACTION
        # Not cut short by a wake, which the sleeper keeps for the sleep below.
        time.sleep(minimum_sleep)
        woken: bool = self.sleeper.sleep(sleep_amount - minimum_sleep)
        return woken

    def _monitor_backoff(self, seconds: float) -> None:
        """Pause for ``seconds`` after a failed iteration.

        Only stopping the monitor cuts the pause short. The sleeper keeps a wake for the next sleep.
        """
        self._monitor_stopping.wait(seconds)

    def wake_monitor(self):
        """Start the next monitor iteration now instead of after the rest of the sleep."""
        if self.sleeper is not None:
            self.sleeper.wake()

    def shutdown_monitor(self):
        self.stop_monitoring()
        if self.sleeper is not None:
            self.sleeper.wake()
        if self.monitor_join:
            log.debug("Joining monitor thread")
            self.monitor_thread.join(self.monitor_join_sleep)
