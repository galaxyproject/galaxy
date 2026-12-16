"""A Pulsar status update arriving after PostgreSQL closed Galaxy's connections, as it does when it restarts."""

import os
from types import SimpleNamespace
from typing import (
    Any,
    cast,
)
from uuid import uuid4

import pytest
from sqlalchemy import (
    create_engine,
    text,
)
from sqlalchemy.engine import make_url
from sqlalchemy.pool import (
    NullPool,
    QueuePool,
)

from galaxy import model
from galaxy.app_unittest_utils.galaxy_mock import MockApp
from galaxy.jobs.handler import JobHandlerQueue
from galaxy.jobs.runners.pulsar import PulsarMQJobRunner
from galaxy.model.database_utils import DbUrl
from galaxy.model.unittest_utils.model_testing_utils import create_and_drop_database


class _JobQueue(JobHandlerQueue):
    def __init__(self, sa_session):
        self.sa_session = sa_session

    def job_wrapper(self, job, use_persisted_destination=False):
        return cast(Any, SimpleNamespace(job_id=job.id, job_destination=None))


@pytest.fixture
def database_connection():
    connection = os.environ.get("GALAXY_TEST_DBURI") or os.environ.get("GALAXY_TEST_CONNECT_POSTGRES_URI")
    if not connection or make_url(connection).get_backend_name() != "postgresql":
        pytest.skip("Set GALAXY_TEST_DBURI to a PostgreSQL URL, so that the server can close Galaxy's connections")
    url = make_url(connection).set(database=f"galaxytest_pulsar_{uuid4().hex}")
    connection = url.render_as_string(hide_password=False)
    with create_and_drop_database(DbUrl(connection)):
        yield connection


def _close_galaxy_connections(database_connection: str) -> None:
    engine = create_engine(database_connection, poolclass=NullPool)
    with engine.connect() as connection:
        terminated = connection.execute(
            text(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity"
                " WHERE datname = current_database() AND pid <> pg_backend_pid()"
            )
        ).all()
    engine.dispose()
    assert terminated and all(row[0] for row in terminated)


def test_status_update_after_database_closed_connections_is_handled(database_connection):
    app = MockApp(database_connection=database_connection)
    try:
        app.config.server_name = "handler_0"
        jobs = []
        for _ in range(2):
            job = model.Job()
            job.handler = "handler_0"
            job.state = model.Job.states.QUEUED
            app.model.session.add(job)
            jobs.append(job)
        app.model.session.commit()
        job_ids = [job.id for job in jobs]
        cast(Any, app).job_manager = SimpleNamespace(
            job_handler=SimpleNamespace(job_queue=_JobQueue(app.model.session))
        )
        runner = PulsarMQJobRunner(
            app, 1, galaxy_url="https://galaxy.example.org", amqp_url="amqp://guest:guest@localhost:5672//"
        )
        handled: list[int] = []
        cast(Any, runner)._job_state = lambda job, job_wrapper: job_wrapper
        cast(Any, runner)._update_job_state_for_status = lambda job_state, status, full_status=None: handled.append(
            job_state.job_id
        )
        async_update = runner._PulsarJobRunner__async_update  # type: ignore[attr-defined]

        async_update({"job_id": str(job_ids[0]), "status": "running"})
        # Status updates can be hours apart, the thread receiving them must not keep a connection in between.
        pool = app.model.engine.pool
        assert isinstance(pool, QueuePool)
        assert pool.checkedout() == 0

        _close_galaxy_connections(database_connection)
        async_update({"job_id": str(job_ids[1]), "status": "running"})

        assert handled == job_ids
    finally:
        app.model.session.remove()
        app.model.engine.dispose()
