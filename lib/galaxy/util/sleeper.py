import threading


class Sleeper:
    """
    Provides a 'sleep' method that sleeps for a number of seconds *unless*
    the wake method is called (from a different thread).

    A wake that arrives while nobody sleeps is kept, so the next sleep returns at once: a
    monitor woken while it works does not miss the work it was woken for.
    """

    def __init__(self) -> None:
        self.condition = threading.Condition()
        self.woken = False

    def sleep(self, seconds: float) -> bool:
        """Return whether a wake ended the sleep before ``seconds`` passed."""
        with self.condition:
            if not self.woken:
                self.condition.wait(seconds)
            woken = self.woken
            self.woken = False
        return woken

    def wake(self) -> None:
        with self.condition:
            self.woken = True
            self.condition.notify()
