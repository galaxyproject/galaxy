"""Tests for the job handler queue that stops and deletes jobs on behalf of users."""

from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest

from galaxy.jobs.handler import (
    DefaultJobDispatcher,
    JobHandlerStopQueue,
)
from galaxy.model import Job
from galaxy.model.unittest_utils.data_app import (
    GalaxyDataTestApp,
    GalaxyDataTestConfig,
)

SERVER_NAME = "main"
RUNNER_NAME = "recording"


class StopQueueApp(GalaxyDataTestApp):
    toolbox: Any = SimpleNamespace(tool_for_job=lambda *args, **kwargs: None)
    job_config: Any


class RecordingRunner:
    """Records the job state that other threads can see when a job is killed."""

    def __init__(self, app: GalaxyDataTestApp):
        self.app = app
        self.kills: list[tuple[int, str]] = []
        self.on_stop: Callable[[int], None] | None = None

    def stop_job(self, job_wrapper):
        self.kills.append((job_wrapper.job_id, committed_state(self.app, job_wrapper.job_id)))
        if self.on_stop:
            self.on_stop(job_wrapper.job_id)


def committed_state(app: GalaxyDataTestApp, job_id: int) -> str:
    with app.model.new_session() as session:
        job = session.get(Job, job_id)
        assert job
        return job.state


@pytest.fixture(scope="module")
def app(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp("job_stop_queue")
    # Sessions share the connection of an in-memory database and would see each other's uncommitted changes.
    config = GalaxyDataTestConfig(
        root=str(tmp_path),
        database_connection=f"sqlite:///{tmp_path}/galaxy.sqlite",
        server_name=SERVER_NAME,
        track_jobs_in_database=True,
        enable_celery_tasks=False,
    )
    app = StopQueueApp(config)
    yield app
    app.model.session.remove()
    app.model.engine.dispose()


@pytest.fixture
def runner(app):
    return RecordingRunner(app)


@pytest.fixture
def stop_queue(app, runner):
    app.job_config = SimpleNamespace(
        dynamic_params=None,
        get_job_runner_plugins=lambda server_name: {RUNNER_NAME: runner},
        convert_legacy_destinations=lambda runners: None,
    )
    return JobHandlerStopQueue(app, DefaultJobDispatcher(app))


def create_job(app: GalaxyDataTestApp, state: str, tool_stderr: str | None = None) -> int:
    job = Job()
    job.state = state
    job.handler = SERVER_NAME
    job.job_runner_name = RUNNER_NAME
    job.tool_stderr = tool_stderr
    session = app.model.session
    session.add(job)
    session.commit()
    job_id = job.id
    session.remove()
    return job_id


def monitor_step(stop_queue: JobHandlerStopQueue):
    stop_queue._JobHandlerStopQueue__monitor_step()  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    "requested_state,tool_stderr,final_state",
    [
        (Job.states.STOPPING, None, Job.states.STOPPED),
        (Job.states.DELETING, None, Job.states.DELETED),
        (Job.states.DELETING, "stopped by an administrator", Job.states.ERROR),
    ],
)
def test_state_is_committed_before_kill(app, runner, stop_queue, requested_state, tool_stderr, final_state):
    job_id = create_job(app, requested_state, tool_stderr=tool_stderr)

    monitor_step(stop_queue)

    assert runner.kills == [(job_id, final_state)]


def test_failed_kill_is_retried_and_does_not_affect_other_jobs(app, runner, stop_queue):
    failing_id = create_job(app, Job.states.DELETING)
    other_id = create_job(app, Job.states.STOPPING)

    def fail_first_job(job_id):
        if job_id == failing_id:
            raise Exception("runner is unreachable")

    runner.on_stop = fail_first_job
    monitor_step(stop_queue)
    assert runner.kills == [(failing_id, Job.states.DELETED), (other_id, Job.states.STOPPED)]

    runner.kills.clear()
    runner.on_stop = None
    monitor_step(stop_queue)
    assert runner.kills == [(failing_id, Job.states.DELETED)]

    runner.kills.clear()
    monitor_step(stop_queue)
    assert runner.kills == []


def test_runner_can_commit_while_stopping_a_job(app, runner, stop_queue):
    # The Kubernetes runner does this when it removes the entry points of an interactive tool.
    job_ids = [create_job(app, Job.states.STOPPING) for _ in range(2)]
    runner.on_stop = lambda job_id: app.model.session.commit()

    monitor_step(stop_queue)
    monitor_step(stop_queue)

    assert runner.kills == [(job_id, Job.states.STOPPED) for job_id in job_ids]
