"""Serialize tool shed repository operations across Galaxy processes and threads.

Installs (including updates), uninstalls, deactivations, activations and
metadata resets change the install database, the repository directories and
the shed tool and data manager confs together. Every Galaxy process that shares
the install database takes the same lock around these operations, so they run
one at a time and each one reads the confs only after the previous one has
written them.

On PostgreSQL the lock is a transaction-level advisory lock, held in a
transaction on a dedicated connection from the install database engine. Ending
that transaction releases it on every way out of the operation: the commit
when it finishes, the rollback when it raises or when the connection returns to
the pool, and the end of the session when the holding process dies. A pgbouncer
in transaction-pooling mode also keeps one server connection for the whole
transaction. The transaction runs no queries while the lock is
held, so it has no transaction id and does not hold back vacuum. Other
databases use an ``flock`` on a file in ``data_dir``, which only serializes
processes on the same host. With a SQLite install database every Galaxy
process runs on one host anyway.

A process that has to wait logs that it is waiting, and on PostgreSQL which
backend holds the lock, then waits without a timeout: an install that installs
tool dependencies can legitimately take many minutes.

Operations take the lock before their first database write. A process that
waits for the lock while its own session holds uncommitted row locks could
deadlock with the holder, and PostgreSQL would not detect it, because the two
waits happen on different connections.
"""

import fcntl
import functools
import hashlib
import logging
import os
import threading
from collections.abc import (
    Callable,
    Iterator,
)
from contextlib import contextmanager
from typing import (
    Any,
    Concatenate,
    ParamSpec,
    TypeVar,
)

from sqlalchemy import text
from sqlalchemy.engine import (
    Connection,
    Engine,
)

from galaxy.util import ExecutionTimer

log = logging.getLogger(__name__)

LOCK_FILE_NAME = "tool_shed_repository_operations.lock"
# pg_advisory_xact_lock takes a signed 64-bit key. Deriving it from a name keeps it
# distinct from advisory locks taken by anything else in the same database.
ADVISORY_LOCK_KEY = int.from_bytes(
    hashlib.sha256(b"galaxy.tool_shed.repository_operation").digest()[:8], "big", signed=True
)

P = ParamSpec("P")
R = TypeVar("R")

# Locks this thread holds, keyed by lock identity, with their nesting depth.
_held = threading.local()


@contextmanager
def repository_operation_lock(app: Any) -> Iterator[None]:
    """Hold the repository operation lock of ``app``'s install database.

    Reentrant within a thread: an operation that runs another one (an install
    activating a repository dependency) keeps the lock it already holds.
    """
    engine = app.install_model.engine
    is_postgres = engine.dialect.name == "postgresql"
    identity = str(engine.url) if is_postgres else os.path.join(app.config.data_dir, LOCK_FILE_NAME)
    if not hasattr(_held, "depths"):
        _held.depths = {}
    depths: dict[str, int] = _held.depths
    if depths.get(identity):
        depths[identity] += 1
        try:
            yield
        finally:
            depths[identity] -= 1
        return
    acquire = _advisory_lock(engine) if is_postgres else _file_lock(identity)
    with acquire:
        depths[identity] = 1
        try:
            yield
        finally:
            del depths[identity]


def with_repository_operation_lock(
    method: Callable[Concatenate[Any, P], R],
) -> Callable[Concatenate[Any, P], R]:
    """Run a method of an object with an ``app`` attribute under the repository operation lock."""

    @functools.wraps(method)
    def wrapper(self: Any, *args: P.args, **kwargs: P.kwargs) -> R:
        with repository_operation_lock(self.app):
            return method(self, *args, **kwargs)

    return wrapper


@contextmanager
def _advisory_lock(engine: Engine) -> Iterator[None]:
    with engine.connect() as connection:
        # Under READ COMMITTED the idle transaction keeps no snapshot, so it does not hold back vacuum.
        connection.execution_options(isolation_level="READ COMMITTED")
        with connection.begin():
            # The transaction stays idle while the operation runs on other connections, and neither
            # waiting nor holding has a time limit, so lift any limits the server or connection sets.
            connection.execute(
                text(
                    "SELECT set_config('idle_in_transaction_session_timeout', '0', true),"
                    " set_config('statement_timeout', '0', true),"
                    " set_config('lock_timeout', '0', true)"
                )
            )
            params = {"key": ADVISORY_LOCK_KEY}
            if not connection.execute(text("SELECT pg_try_advisory_xact_lock(:key)"), params).scalar():
                log.info(
                    "Waiting for the tool shed repository operation lock, held by %s",
                    _advisory_lock_holder(connection),
                )
                timer = ExecutionTimer()
                connection.execute(text("SELECT pg_advisory_xact_lock(:key)"), params)
                log.info("Acquired the tool shed repository operation lock %s", timer)
            yield


def _advisory_lock_holder(connection: Connection) -> str:
    # pg_locks splits a bigint advisory lock key into classid (high 32 bits) and objid (low 32 bits).
    holder = connection.execute(
        text(
            "SELECT a.pid, a.application_name, a.client_addr, a.xact_start"
            " FROM pg_locks l JOIN pg_stat_activity a ON a.pid = l.pid"
            " WHERE l.locktype = 'advisory' AND l.granted AND l.objsubid = 1"
            " AND l.classid::bigint = :classid AND l.objid::bigint = :objid"
        ),
        {"classid": (ADVISORY_LOCK_KEY >> 32) & 0xFFFFFFFF, "objid": ADVISORY_LOCK_KEY & 0xFFFFFFFF},
    ).first()
    if holder is None:
        return "a backend that has since released it"
    return (
        f"backend pid {holder.pid} (application_name {holder.application_name!r}, "
        f"client address {holder.client_addr}, since {holder.xact_start})"
    )


@contextmanager
def _file_lock(path: str) -> Iterator[None]:
    with open(path, "a") as lock_file:
        try:
            fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            log.info("Waiting for the tool shed repository operation lock on %s", path)
            timer = ExecutionTimer()
            fcntl.flock(lock_file, fcntl.LOCK_EX)
            log.info("Acquired the tool shed repository operation lock %s", timer)
        yield
