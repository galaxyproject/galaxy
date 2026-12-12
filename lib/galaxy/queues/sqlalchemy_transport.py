"""Kombu's SQLAlchemy transport, changed to end a failed transaction.

Each kombu ``sqlalchemy`` channel keeps one ORM session for its whole life and
never closes it: not when a statement fails, and not when the channel closes.
A failed statement therefore leaves the session's transaction open and keeps
its pooled database connection checked out until the garbage collector finds
the channel. On sqlite, a ``COMMIT`` that fails with ``database is locked``
also keeps the PENDING lock it took, so every later reader and writer of the
control database fails the same way. Each reconnect of a consumer then leaks
another pooled connection until the engine's pool runs out, which kills the
consumer thread with a ``QueuePool`` timeout.

This transport closes the session after any SQLAlchemy error and when its
channel closes, which returns the connection to the pool. SQLAlchemy skips the
rollback on return after a failed ``COMMIT`` because it assumes the
transaction ended, but sqlite keeps it open after a busy ``COMMIT``; so a
sqlite engine rolls back every connection that is returned to its pool.
"""

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from kombu.transport import (
    sqlalchemy as kombu_sqlalchemy,
    TRANSPORT_ALIASES,
)
from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlalchemy.engine.interfaces import DBAPIConnection
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import (
    Session,
    sessionmaker,
)
from sqlalchemy.pool import ConnectionPoolEntry

log = logging.getLogger(__name__)

URL_PREFIX = "sqlalchemy+"
# kombu takes the transport name from a URL up to its first "+", and
# ``Connection.clone()`` keeps that prefix. A Galaxy URL starting with
# ``sqlalchemy+`` therefore gets this alias instead. Passing the class as
# ``transport=`` does not work: kombu would split a database URL such as
# ``postgresql+psycopg://`` again and look for a ``postgresql`` transport.
TRANSPORT_ALIAS = "galaxy_sqlalchemy"


def _rollback_on_checkin(dbapi_connection: DBAPIConnection | None, connection_record: ConnectionPoolEntry) -> None:
    # ``None`` once the pool has invalidated the connection. Without an open
    # transaction, rollback is a no-op in sqlite3.
    if dbapi_connection is not None:
        dbapi_connection.rollback()


class Channel(kombu_sqlalchemy.Channel):  # type: ignore[misc,unused-ignore]  # kombu < 5.7 is untyped
    # Our own engine cache, so a plain kombu channel on the same URL (a Celery
    # broker, say) never hands us an engine without the checkin rollback.
    _engines: dict[str, tuple[Engine, sessionmaker[Session]]] = {}

    def _engine_from_config(self) -> Engine:
        engine: Engine = super()._engine_from_config()
        if engine.dialect.name == "sqlite":
            event.listen(engine, "checkin", _rollback_on_checkin)
        return engine

    @contextmanager
    def _closing_session_on_error(self) -> Iterator[None]:
        try:
            yield
        except SQLAlchemyError:
            self._close_session()
            raise

    def _close_session(self) -> None:
        session, self._session = self._session, None
        if session is not None:
            try:
                session.close()
            except Exception:
                log.debug("Failed to close kombu sqlalchemy session", exc_info=True)

    def _get(self, queue: str, timeout: float | None = None) -> Any:
        with self._closing_session_on_error():
            return super()._get(queue)

    # kombu's sqlalchemy channel already renames ``message`` of the virtual base class.
    def _put(self, queue: str, payload: Any, **kwargs: Any) -> None:  # type: ignore[override]
        with self._closing_session_on_error():
            super()._put(queue, payload, **kwargs)

    def _new_queue(self, queue: str, **kwargs: Any) -> None:
        with self._closing_session_on_error():
            super()._new_queue(queue, **kwargs)

    def _purge(self, queue: str) -> int:
        with self._closing_session_on_error():
            count: int = super()._purge(queue)
            return count

    def _size(self, queue: str) -> int:
        with self._closing_session_on_error():
            size: int = super()._size(queue)
            return size

    def close(self) -> None:
        try:
            super().close()
        finally:
            self._close_session()


class Transport(kombu_sqlalchemy.Transport):  # type: ignore[misc,unused-ignore]  # kombu < 5.7 is untyped
    Channel = Channel


TRANSPORT_ALIASES.setdefault(TRANSPORT_ALIAS, f"{__name__}:Transport")


def kombu_url(url: str) -> str:
    """Return ``url`` with a ``sqlalchemy+`` prefix changed to select this transport."""
    if url.startswith(URL_PREFIX):
        return f"{TRANSPORT_ALIAS}+{url[len(URL_PREFIX) :]}"
    return url
