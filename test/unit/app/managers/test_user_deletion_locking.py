"""Stopping the jobs of a deleted or purged user, while a job handler or Celery task changes one of these jobs."""

import os
import threading
import time
from collections.abc import (
    Callable,
    Iterator,
)
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from galaxy import model
from galaxy.app_unittest_utils.galaxy_mock import MockApp
from galaxy.managers.users import UserManager
from galaxy.model.database_utils import DbUrl
from galaxy.model.unittest_utils.model_testing_utils import create_and_drop_database

# GALAXY_TEST_DBURI='postgresql://postgres:postgres@localhost:5432/postgres'
DB_URI = os.environ.get("GALAXY_TEST_DBURI", "")

pytestmark = pytest.mark.skipif(
    not DB_URI.startswith("postgres"), reason="needs concurrent transactions, set GALAXY_TEST_DBURI to a postgres URL"
)

STATES = model.Job.states

DeleteUser = Callable[[MockApp, int], None]


@pytest.fixture(scope="module")
def app() -> Iterator[MockApp]:
    url = make_url(DB_URI).set(database=f"galaxytest_user_deletion_{uuid4().hex}").render_as_string(hide_password=False)
    with create_and_drop_database(DbUrl(url)):
        app = MockApp(database_connection=url, allow_user_deletion=True)
        app.config.track_jobs_in_database = True
        try:
            yield app
        finally:
            app.model.context.remove()
            app.model.engine.dispose()


@pytest.fixture
def job_id(app: MockApp) -> int:
    """A job of a new user, with an output dataset in an output collection."""
    user = app[UserManager].create(email=f"{uuid4()}@example.org", username=uuid4().hex, password="123456")
    session = app.model.session
    history = model.History(name="uploads", user=user)
    job = model.Job()
    job.user = user
    job.history = history
    job.state = STATES.NEW
    hda = model.HistoryDatasetAssociation(history=history, extension="txt", create_dataset=True, sa_session=session)
    job.add_output_dataset("output", hda)
    collection = model.DatasetCollection(collection_type="list")
    model.DatasetCollectionElement(collection=collection, element=hda, element_identifier="a")
    hdca = model.HistoryDatasetCollectionAssociation(history=history, collection=collection, name="output list")
    hdca.job = job
    session.add_all([history, job, hda, hdca])
    session.commit()
    return job.id


def _job_session(app: MockApp) -> Session:
    """Session of a job handler or Celery task, configured like production's, see galaxy.model.base."""
    return Session(app.model.engine, autoflush=False)


def _run_in_thread(app: MockApp, target: Callable[[], None]) -> tuple[threading.Thread, list[Exception]]:
    errors: list[Exception] = []

    def run() -> None:
        try:
            target()
        except Exception as e:
            errors.append(e)
        finally:
            # The scoped session of this thread
            app.model.context.remove()

    thread = threading.Thread(target=run)
    thread.start()
    return thread, errors


def _wait_until_blocked(app: MockApp) -> None:
    deadline = time.monotonic() + 30
    with app.model.engine.connect() as conn:
        while time.monotonic() < deadline:
            if conn.execute(
                text(
                    "SELECT count(*) FROM pg_stat_activity"
                    " WHERE datname = current_database() AND wait_event_type = 'Lock'"
                )
            ).scalar():
                return
            # pg_stat_activity is a snapshot taken once per transaction
            conn.commit()
            time.sleep(0.05)
    raise AssertionError("not blocked on a lock")


def _join(thread: threading.Thread, errors: list[Exception]) -> None:
    thread.join(30)
    assert not thread.is_alive()
    assert not errors, errors


def _delete(app: MockApp, user_id: int) -> None:
    user_manager = app[UserManager]
    user_manager.delete(user_manager.by_id(user_id))


def _purge(app: MockApp, user_id: int) -> None:
    user_manager = app[UserManager]
    user_manager.purge(user_manager.by_id(user_id))


class JobTransaction:
    """Two steps of a transaction that changes a job, the user is deleted in between."""

    def __init__(self, session: Session, job: model.Job) -> None:
        self.session = session
        self.job = job

    def before(self) -> None:
        self.job.set_state(STATES.QUEUED)

    def after(self) -> None:
        raise NotImplementedError


class UpdatesJobTwice(JobTransaction):
    """
    Like the setup_fetch_data task.

    PostgreSQL checks the foreign keys of a row that the same transaction has already written even if they don't
    change, so the second update locks the row of the job's user.
    """

    def after(self) -> None:
        self.job.job_runner_name = "celery"
        self.job.handler = "celery_worker"
        self.session.flush()


class UpdatesOutputCollections(JobTransaction):
    """Like JobWrapper.change_state."""

    def after(self) -> None:
        self.job.update_output_states(supports_skip_locked=True)


class ChargesUser(JobTransaction):
    """Like JobWrapper.finish, which increases the user's disk usage before it changes the job."""

    def before(self) -> None:
        user = self.job.user
        assert user
        user.adjust_total_disk_usage(10, None)
        self.session.flush([user])

    def after(self) -> None:
        self.job.set_state(STATES.RUNNING)


@pytest.mark.parametrize("job_transaction_class", [UpdatesJobTwice, UpdatesOutputCollections, ChargesUser])
@pytest.mark.parametrize("delete_user", [_delete, _purge])
def test_no_deadlock(
    app: MockApp, job_id: int, delete_user: DeleteUser, job_transaction_class: type[JobTransaction]
) -> None:
    with _job_session(app) as session:
        job = session.get(model.Job, job_id)
        assert job and job.user_id
        user_id = job.user_id
        job_transaction = job_transaction_class(session, job)
        job_transaction.before()
        thread, errors = _run_in_thread(app, lambda: delete_user(app, user_id))
        _wait_until_blocked(app)
        job_transaction.after()
        session.commit()
        _join(thread, errors)
        session.expire_all()
        assert job.state == STATES.DELETING
        assert job.user and job.user.deleted
        assert job.user.purged == (delete_user is _purge)
        assert job.output_datasets[0].dataset.deleted


@pytest.mark.parametrize("delete_user", [_delete, _purge])
def test_job_finished_meanwhile_is_not_stopped(app: MockApp, job_id: int, delete_user: DeleteUser) -> None:
    with _job_session(app) as session:
        job = session.get(model.Job, job_id)
        assert job and job.user_id
        user_id = job.user_id
        job.set_state(STATES.OK)
        session.flush()
        thread, errors = _run_in_thread(app, lambda: delete_user(app, user_id))
        _wait_until_blocked(app)
        session.commit()
        _join(thread, errors)
        session.expire_all()
        assert job.state == STATES.OK
        assert job.user and job.user.deleted


def test_stopped_job_is_not_queued(app: MockApp, job_id: int) -> None:
    session = app.model.session
    job = session.get(model.Job, job_id)
    assert job and job.user
    app[UserManager].delete(job.user, flush=False)
    session.flush()
    changed: list[bool] = []

    def queue() -> None:
        with _job_session(app) as job_session:
            queued_job = job_session.get(model.Job, job_id)
            assert queued_job and queued_job.state == STATES.NEW
            changed.append(queued_job.set_state(STATES.QUEUED))
            job_session.commit()

    thread, errors = _run_in_thread(app, queue)
    _wait_until_blocked(app)
    session.commit()
    _join(thread, errors)
    assert changed == [False]
    session.refresh(job)
    assert job.state == STATES.DELETING
