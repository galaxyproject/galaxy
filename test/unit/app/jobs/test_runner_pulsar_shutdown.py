"""Pulsar status updates that arrive around a handler shutdown."""

import threading
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import (
    Any,
    cast,
)

import pytest

from galaxy import model
from galaxy.app_unittest_utils.galaxy_mock import MockApp
from galaxy.jobs import MinimalJobWrapper
from galaxy.jobs.handler import JobHandlerQueue
from galaxy.jobs.job_destination import JobDestination
from galaxy.jobs.runners.pulsar import PulsarMQJobRunner
from galaxy.schema.states import JobState


class _JobWrapper(MinimalJobWrapper):
    """A job wrapper for a job without a tool, object store or destination."""

    def __init__(self, job, app, directory):
        super().__init__(job, app, tool=cast(Any, SimpleNamespace(old_id="tool")))
        self.set_cached_job_destination(JobDestination())
        self.directory = directory

    @property
    def working_directory(self):
        return self.directory


class _JobQueue(JobHandlerQueue):
    def __init__(self, app, directory):
        self.app = app
        self.sa_session = app.model.session
        self.directory = directory

    def job_wrapper(self, job, use_persisted_destination=False):
        return cast(Any, _JobWrapper(job, self.app, self.directory))


class _RecordingRunner(PulsarMQJobRunner):
    """Records the jobs it finishes, and the status it finishes them with, instead of finishing them."""

    def __init__(self, *args, **kwds):
        super().__init__(*args, **kwds)
        self.finished: list[tuple[int, str]] = []
        self.failed: list[tuple[int, str]] = []

    def finish_job(self, job_state):
        job_id = job_state.job_wrapper.job_id
        self.finished.append((job_id, self.client_manager.status_cache[str(job_id)]["status"]))

    def _fail_staged_job(self, job_state, full_status):
        self.failed.append((job_state.job_wrapper.job_id, full_status["status"]))
        self._staged_failures.discard(job_state.job_wrapper.job_id)


class _Handlers:
    """Starts runners that share a database, a job working directory and a message broker."""

    def __init__(self, directory: Path):
        # The runner's threads each open a connection, which an in-memory database would not share.
        self.app = MockApp(database_connection=f"sqlite:///{directory / 'galaxy.sqlite'}?check_same_thread=False")
        self.app.config.server_name = "handler_0"
        self.app.config.monitor_thread_join_timeout = 1
        self.job_queue = _JobQueue(self.app, str(directory))
        cast(Any, self.app).job_manager = SimpleNamespace(job_handler=SimpleNamespace(job_queue=self.job_queue))
        self.amqp_key_prefix = f"pulsar_{uuid.uuid4().hex}_"
        self.release_workers = threading.Event()
        self.runners: list[_RecordingRunner] = []

    def start_runner(self) -> _RecordingRunner:
        runner = _RecordingRunner(
            self.app,
            1,
            galaxy_url="https://galaxy.example.org",
            amqp_url="memory://",
            amqp_key_prefix=self.amqp_key_prefix,
        )
        runner.start()
        self.runners.append(runner)
        # Until the queue exists, which is when the consumer thread gets to it, messages for it are dropped.
        exchange = runner.client_manager.exchange
        with exchange.connection(exchange.url) as connection:
            exchange._PulsarExchange__queue("status_update")(connection.default_channel).declare()
        return runner

    def create_job(self) -> int:
        job = model.Job()
        job.handler = "handler_0"
        job.state = model.Job.states.RUNNING
        self.app.model.session.add(job)
        self.app.model.session.commit()
        return job.id

    def get_job(self, job_id: int) -> model.Job:
        job = self.app.model.session.get(model.Job, job_id)
        assert job
        return job

    def set_job_state(self, job_id: int, state: JobState) -> None:
        self.get_job(job_id).set_state(state)
        self.app.model.session.commit()

    def recover(self, runner: _RecordingRunner, job_id: int) -> None:
        job = self.get_job(job_id)
        runner.recover(job, self.job_queue.job_wrapper(job))

    def occupy_worker(self, runner: _RecordingRunner) -> None:
        """Keep the runner's only worker busy, like a slow finish."""
        occupied = threading.Event()

        def work(_):
            occupied.set()
            self.release_workers.wait(30)

        runner.work_queue.put((work, SimpleNamespace(get_id_tag=lambda: "slow", _job_io=None)))
        assert occupied.wait(10)

    def publish(self, runner: _RecordingRunner, job_id: int, status: str) -> None:
        full_status: dict[str, Any] = {
            "job_id": str(job_id),
            "status": status,
            "stdout": "",
            "stderr": "",
            "returncode": 0,
        }
        if status == "failed":
            full_status["metadata_directory_contents"] = []
        runner.client_manager.exchange.publish("status_update", full_status)

    def stop(self) -> None:
        self.release_workers.set()
        for runner in self.runners:
            runner.client_manager.shutdown(ensure_cleanup=True)
            runner._stop_worker_threads()


@pytest.fixture
def handlers(tmp_path):
    handlers = _Handlers(tmp_path)
    yield handlers
    handlers.stop()


def _wait_for(condition) -> None:
    deadline = time.monotonic() + 10
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.05)


def test_status_arriving_during_shutdown_is_left_to_another_handler(handlers):
    job_id = handlers.create_job()
    runner = handlers.start_runner()
    handlers.occupy_worker(runner)
    handlers.app.config.monitor_thread_join_timeout = 30
    shutdown = threading.Thread(target=runner.shutdown)
    shutdown.start()
    _wait_for(lambda: runner._should_stop)
    handlers.publish(runner, job_id, "complete")
    runner.client_manager.callback_thread.join(5)
    handlers.release_workers.set()
    shutdown.join(10)
    assert runner.finished == []

    other = handlers.start_runner()

    _wait_for(lambda: other.finished == [(job_id, "complete")])


def test_status_waiting_in_broker_at_startup_is_handled_once(handlers):
    job_id = handlers.create_job()
    runner = handlers.start_runner()
    handlers.occupy_worker(runner)
    handlers.publish(runner, job_id, "complete")
    _wait_for(lambda: runner.work_queue.qsize() == 1)
    handlers.recover(runner, job_id)
    handlers.publish(runner, job_id, "complete")
    handlers.publish(runner, handlers.create_job(), "complete")
    _wait_for(lambda: runner.work_queue.qsize() >= 2)
    assert runner.work_queue.qsize() == 2


def test_final_status_of_resubmitted_job_is_handled(handlers):
    job_id = handlers.create_job()
    runner = handlers.start_runner()
    handlers.publish(runner, job_id, "failed")
    _wait_for(lambda: len(runner.failed) == 1)
    # Another handler may submit the next attempt, so this runner only sees the change in the database.
    handlers.set_job_state(job_id, model.Job.states.RESUBMITTED)
    handlers.publish(runner, job_id, "failed")
    _wait_for(lambda: len(runner.failed) == 2)
    handlers.set_job_state(job_id, model.Job.states.RUNNING)

    handlers.publish(runner, job_id, "complete")

    _wait_for(lambda: runner.finished == [(job_id, "complete")])
