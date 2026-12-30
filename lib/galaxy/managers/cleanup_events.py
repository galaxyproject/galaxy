"""
Record what Galaxy deletes or purges on its own behalf, rather than on a user's request.

A cleanup event says why the cleanup ran, and its associations say what it
removed. ``scripts/cleanup_datasets/pgcleanup.py`` writes to the same tables.

To purge as Galaxy, create an event and pass its id as ``cleanup_event_id`` to
the ``purge`` method of the history, HDA or dataset manager.
"""

from collections.abc import Iterable

from sqlalchemy.orm import (
    scoped_session,
    Session,
)

from galaxy.model import (
    CleanupEvent,
    CleanupEventDatasetAssociation,
    CleanupEventHistoryAssociation,
)


def create_cleanup_event(session: Session | scoped_session[Session], message: str) -> CleanupEvent:
    """Create and commit an event, so that Celery tasks given its id can find it."""
    event = CleanupEvent(message=message)
    session.add(event)
    session.commit()
    return event


def record_histories(
    session: Session | scoped_session[Session], cleanup_event_id: int, history_ids: Iterable[int]
) -> None:
    """Record that the event deleted or purged the histories. The caller commits."""
    session.add_all(
        CleanupEventHistoryAssociation(cleanup_event_id=cleanup_event_id, history_id=history_id)
        for history_id in history_ids
    )


def record_datasets(
    session: Session | scoped_session[Session], cleanup_event_id: int, dataset_ids: Iterable[int]
) -> None:
    """Record that the event purged the datasets. The caller commits."""
    session.add_all(
        CleanupEventDatasetAssociation(cleanup_event_id=cleanup_event_id, dataset_id=dataset_id)
        for dataset_id in dataset_ids
    )
