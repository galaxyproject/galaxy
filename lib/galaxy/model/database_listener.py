"""Receive PostgreSQL notifications (``LISTEN``/``NOTIFY``) in Galaxy processes.

PostgreSQL delivers a notification when the transaction that sent it commits, so a
listener learns about a change exactly when other connections can see it. Galaxy uses
notifications only to act on a change sooner: whatever listens must still find the
change on its own, because notifications are lost while a listener is disconnected,
and SQLite and connection poolers in transaction mode do not deliver them at all.
"""

import logging
import select
import threading
from collections import defaultdict
from collections.abc import (
    Callable,
    Iterable,
    Iterator,
)
from typing import Any

from sqlalchemy.engine import Engine

from galaxy.model.triggers.update_audit_table import NOTIFY_CHANNEL as HISTORY_UPDATE_CHANNEL

try:
    import psycopg
except ImportError:
    psycopg = None  # type: ignore[assignment, unused-ignore]
try:
    import psycopg2
except ImportError:
    psycopg2 = None

log = logging.getLogger(__name__)

NotificationCallback = Callable[[set[str]], None]

RECONNECT_SECONDS = 10.0
POLL_SECONDS = 1.0


class PgListenConnection:
    """Thin DBAPI-level adapter for PostgreSQL LISTEN/NOTIFY.

    Hides the receiving-API differences between psycopg2 (``conn.poll()`` +
    ``conn.notifies`` list, driven by ``select.select``) and psycopg3
    (``conn.notifies(timeout=...)`` generator). The SA URL is used to inherit
    DSN / SSL / auth config, but the connection itself is opened directly with
    the DBAPI driver so it stays outside the SA pool — LISTEN connections must
    live for the lifetime of the listener and never be returned to the pool.
    """

    # Typed once at the class level so both driver branches can assign without
    # re-annotating the same attribute.
    _conn: Any
    driver: str

    def __init__(self, engine: Engine) -> None:
        # Strip the SA ``+driver`` suffix so the raw DBAPI libraries accept the URL.
        dsn = engine.url.set(drivername="postgresql").render_as_string(hide_password=False)
        driver = engine.dialect.driver
        if driver == "psycopg":
            self._conn = psycopg.connect(dsn, autocommit=True)
            self.driver = "psycopg3"
        else:
            self._conn = psycopg2.connect(dsn)
            self._conn.autocommit = True  # same effect as set_isolation_level(AUTOCOMMIT)
            self.driver = "psycopg2"

    def listen(self, channel: str) -> None:
        with self._conn.cursor() as cursor:
            cursor.execute(f"LISTEN {channel};")

    def close(self) -> None:
        try:
            self._conn.close()
        except Exception:
            log.debug("Error closing LISTEN connection", exc_info=True)

    def poll(self, timeout: float) -> Iterator[tuple[str, str]]:
        """Block up to ``timeout`` seconds and yield ``(channel, payload)`` of each notification.

        Returns an empty iterator on timeout so callers can uniformly treat
        "nothing received in this tick" regardless of driver.
        """
        if self.driver == "psycopg3":
            # psycopg3: notifies() is a blocking generator bounded by ``timeout``.
            yield from ((n.channel, n.payload) for n in self._conn.notifies(timeout=timeout))
            return
        # psycopg2: block on the socket via select(), then drain notifies list.
        if select.select([self._conn], [], [], timeout) == ([], [], []):
            return
        self._conn.poll()
        while self._conn.notifies:
            notify = self._conn.notifies.pop(0)
            yield notify.channel, notify.payload


class DatabaseChangeListener:
    """Pass the notifications of the database to the parts of this process that subscribed to their channel.

    One thread and one database connection serve all subscribers of a process. The thread
    connects once a subscriber exists and the listener is started, which the app does after
    forking, and reconnects after losing its connection. Callbacks run on the listener's
    thread with the set of payloads received together, so they should only hand work over,
    e.g. wake a monitor. On SQLite the listener does nothing.
    """

    def __init__(self, engine: Engine) -> None:
        self._engine = engine
        self.enabled = engine.dialect.name == "postgresql"
        self._subscribers: dict[str, list[NotificationCallback]] = defaultdict(list)
        self._lock = threading.Lock()
        self._exit = threading.Event()
        self._started = False
        self._thread: threading.Thread | None = None
        self._listening: frozenset[str] = frozenset()

    @property
    def listening(self) -> bool:
        """Whether notifications are currently received, so subscribers can skip work that only serves them."""
        return bool(self._listening)

    def subscribe(self, channel: str, callback: NotificationCallback) -> None:
        if not self.enabled:
            return
        with self._lock:
            self._subscribers[channel].append(callback)
            start = self._started and self._thread is None
        if start:
            self._start_thread()

    def start(self) -> None:
        if not self.enabled:
            return
        with self._lock:
            self._started = True
            start = bool(self._subscribers) and self._thread is None
        if start:
            self._start_thread()

    def shutdown(self) -> None:
        self._exit.set()
        if self._thread is not None:
            self._thread.join(timeout=5)

    def _start_thread(self) -> None:
        with self._lock:
            if self._thread is not None:
                return
            self._thread = threading.Thread(target=self._run, name="DatabaseChangeListener", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        connection_failed = False
        while not self._exit.is_set():
            connection = None
            try:
                connection = PgListenConnection(self._engine)
                self._listening = frozenset()
                if connection_failed:
                    log.info("Receiving database notifications again")
                connection_failed = False
                while not self._exit.is_set():
                    self._listen_to_new_channels(connection)
                    payloads: dict[str, set[str]] = defaultdict(set)
                    for channel, payload in connection.poll(POLL_SECONDS):
                        payloads[channel].add(payload)
                    for channel, channel_payloads in payloads.items():
                        self._notify(channel, channel_payloads)
            except Exception:
                if not connection_failed:
                    log.warning(
                        "Cannot receive database notifications, polling only until the listener reconnects",
                        exc_info=True,
                    )
                connection_failed = True
            finally:
                self._listening = frozenset()
                if connection is not None:
                    connection.close()
            self._exit.wait(RECONNECT_SECONDS)

    def _listen_to_new_channels(self, connection: PgListenConnection) -> None:
        with self._lock:
            channels = frozenset(self._subscribers)
        for channel in channels - self._listening:
            connection.listen(channel)
            log.debug("Listening to database notifications on channel %s", channel)
        self._listening = channels

    def _notify(self, channel: str, payloads: set[str]) -> None:
        with self._lock:
            callbacks = list(self._subscribers[channel])
        for callback in callbacks:
            try:
                callback(payloads)
            except Exception:
                log.exception("Failed to handle notifications on channel %s", channel)


class HistoryUpdateWatch:
    """Wake a monitor when one of the histories it watches is updated.

    The history audit triggers announce the id of each history whose datasets, collections
    or own row changed, e.g. because a job finished. The monitor's thread replaces the
    watched ids and takes the updated ones, the listener's thread records updates.
    """

    def __init__(self, listener: DatabaseChangeListener, wake: Callable[[], None]) -> None:
        self._listener = listener
        self._wake = wake
        self._lock = threading.Lock()
        self._history_ids: frozenset[int] = frozenset()
        self._updated: set[int] = set()
        listener.subscribe(HISTORY_UPDATE_CHANNEL, self._on_update)

    @property
    def active(self) -> bool:
        """Whether updates arrive, so that finding the histories to watch is worth a query."""
        return self._listener.listening

    def watch(self, history_ids: Iterable[int | None]) -> None:
        with self._lock:
            self._history_ids = frozenset(history_id for history_id in history_ids if history_id is not None)
            self._updated &= self._history_ids

    def take_updated(self) -> frozenset[int]:
        """Return the watched histories updated since the last call."""
        with self._lock:
            updated = frozenset(self._updated)
            self._updated.clear()
        return updated

    def _on_update(self, payloads: set[str]) -> None:
        with self._lock:
            updated = self._history_ids.intersection(int(payload) for payload in payloads if payload.isdigit())
            self._updated |= updated
        if updated:
            self._wake()
