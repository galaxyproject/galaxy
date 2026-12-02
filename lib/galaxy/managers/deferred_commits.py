"""Group the commits of several managers into one transaction that the caller commits or rolls back."""

from collections.abc import (
    Callable,
    Iterator,
)
from contextlib import contextmanager
from contextvars import ContextVar

from sqlalchemy.orm import (
    scoped_session,
    Session,
)

_deferring_commits: ContextVar[bool] = ContextVar("deferring_commits", default=False)
_rollback_callbacks: ContextVar[list[Callable[[], None]] | None] = ContextVar("rollback_callbacks", default=None)


@contextmanager
def deferred_commits() -> Iterator[list[Callable[[], None]]]:
    """Make ``commit_unless_deferred`` flush instead of commit while the block runs.

    Yields the callbacks ``on_rollback`` registers; pass them to ``rollback`` if the caller rolls back.
    """
    callbacks: list[Callable[[], None]] = []
    token = _deferring_commits.set(True)
    callbacks_token = _rollback_callbacks.set(callbacks)
    try:
        yield callbacks
    finally:
        _rollback_callbacks.reset(callbacks_token)
        _deferring_commits.reset(token)


def commit_unless_deferred(session: Session | scoped_session[Session]) -> None:
    """Commit ``session``, or flush it inside ``deferred_commits``, where the caller commits or rolls back."""
    if _deferring_commits.get():
        session.flush()
    else:
        session.commit()


def on_rollback(callback: Callable[[], None]) -> None:
    """Inside ``deferred_commits``, run ``callback`` if the transaction is rolled back.

    For state outside the database built from rows the rollback removes, such as a loaded tool.
    """
    if (callbacks := _rollback_callbacks.get()) is not None:
        callbacks.append(callback)


def rollback(session: Session | scoped_session[Session], callbacks: list[Callable[[], None]]) -> None:
    """Roll back ``session`` and undo what ``callbacks`` from ``deferred_commits`` cover, newest first."""
    session.rollback()
    for callback in reversed(callbacks):
        callback()
