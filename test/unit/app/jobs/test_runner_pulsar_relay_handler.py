"""Only the owning handler acts on a status update that pulsar-relay delivers to every handler."""

from types import SimpleNamespace
from typing import (
    Any,
    cast,
)

from sqlalchemy import select

from galaxy import model
from galaxy.app_unittest_utils.galaxy_mock import MockApp
from galaxy.jobs.handler import JobHandlerQueue
from galaxy.jobs.runners.pulsar import PulsarMQJobRunner


class _JobQueue(JobHandlerQueue):
    """Records which jobs got a JobWrapper instead of building one."""

    def __init__(self, sa_session):
        self.sa_session = sa_session
        self.wrapped: list[int] = []

    def job_wrapper(self, job, use_persisted_destination=False):
        self.wrapped.append(job.id)
        return cast(Any, SimpleNamespace(job=job, job_destination=None))


def _deliver(server_name: str, job_handler: str, **runner_params: str) -> tuple[list[str], list[int], str | None]:
    """Deliver a ``complete`` status for a job owned by ``job_handler`` to a handler named ``server_name``.

    Returns the status updates acted on, the ids of the jobs wrapped, and the job's handler afterwards.
    """
    app = MockApp()
    app.config.server_name = server_name
    job = model.Job()
    job.handler = job_handler
    app.model.session.add(job)
    app.model.session.commit()
    queue = _JobQueue(app.model.session)
    cast(Any, app).job_manager = SimpleNamespace(job_handler=SimpleNamespace(job_queue=queue))
    runner = PulsarMQJobRunner(app, 1, galaxy_url="https://galaxy.example.org", **runner_params)
    updates: list[str] = []
    cast(Any, runner)._job_state = lambda job, job_wrapper: job_wrapper
    cast(Any, runner)._update_job_state_for_status = lambda job_state, status, full_status=None: updates.append(status)
    job_id = job.id
    runner._PulsarJobRunner__async_update({"job_id": str(job_id), "status": "complete"})  # type: ignore[attr-defined]
    # The update releases the session, which detaches ``job``.
    return updates, queue.wrapped, app.model.session.scalar(select(model.Job.handler).where(model.Job.id == job_id))


def test_relay_update_is_left_to_the_owning_handler():
    updates, wrapped, handler = _deliver("handler_1", "handler_0", relay_url="https://relay.example.org")
    assert updates == []
    assert wrapped == []
    # Every handler polling the relay receives the message, so none but the owner may claim the job.
    assert handler == "handler_0"


def test_relay_update_is_handled_by_the_owning_handler():
    updates, wrapped, handler = _deliver("handler_0", "handler_0", relay_url="https://relay.example.org")
    assert updates == ["complete"]
    assert len(wrapped) == 1
    assert handler == "handler_0"


def test_amqp_update_is_handled_by_whichever_handler_receives_it():
    updates, wrapped, handler = _deliver("handler_1", "handler_0", amqp_url="amqp://guest:guest@localhost:5672//")
    assert updates == ["complete"]
    assert len(wrapped) == 1
    # The terminal message reached this handler only, so it claims the job for startup recovery.
    assert handler == "handler_1"
