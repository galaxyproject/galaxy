import threading
import time

from galaxy.util.sleeper import Sleeper


def test_wake_cuts_sleep_short() -> None:
    sleeper = Sleeper()
    timer = threading.Timer(0.1, sleeper.wake)
    timer.start()
    start = time.monotonic()
    assert sleeper.sleep(30)
    assert time.monotonic() - start < 10
    timer.join()


def test_wake_while_not_sleeping_ends_next_sleep() -> None:
    sleeper = Sleeper()
    sleeper.wake()
    start = time.monotonic()
    assert sleeper.sleep(30)
    assert time.monotonic() - start < 10


def test_wake_is_consumed_by_one_sleep() -> None:
    sleeper = Sleeper()
    sleeper.wake()
    sleeper.sleep(30)
    start = time.monotonic()
    assert not sleeper.sleep(0.2)
    assert time.monotonic() - start >= 0.2
