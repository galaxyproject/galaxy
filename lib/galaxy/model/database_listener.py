"""Receive PostgreSQL notifications (``LISTEN``/``NOTIFY``) in Galaxy processes."""

import logging
import select
from collections.abc import Iterator
from typing import Any

from sqlalchemy.engine import Engine

try:
    import psycopg
except ImportError:
    psycopg = None  # type: ignore[assignment, unused-ignore]
try:
    import psycopg2
except ImportError:
    psycopg2 = None

log = logging.getLogger(__name__)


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
