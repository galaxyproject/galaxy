"""Group the commits of several managers into one transaction that the caller commits or rolls back."""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from sqlalchemy.orm import (
    scoped_session,
    Session,
)

_deferring_commits: ContextVar[bool] = ContextVar("deferring_commits", default=False)


@contextmanager
def deferred_commits() -> Iterator[None]:
    """Make ``commit_unless_deferred`` flush instead of commit while the block runs."""
    token = _deferring_commits.set(True)
    try:
        yield
    finally:
        _deferring_commits.reset(token)


def commit_unless_deferred(session: Session | scoped_session[Session]) -> None:
    """Commit ``session``, or flush it inside ``deferred_commits``, where the caller commits or rolls back."""
    if _deferring_commits.get():
        session.flush()
    else:
        session.commit()
