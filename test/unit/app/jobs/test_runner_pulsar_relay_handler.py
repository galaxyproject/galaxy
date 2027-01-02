"""Which handler acts on a Pulsar status update, and which updates it ignores."""

from types import SimpleNamespace
from typing import (
    Any,
    cast,
)

import pytest
from sqlalchemy import (
    select,
    update,
)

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


def _deliver(
    server_name: str,
    job_handler: str,
    state: str = model.Job.states.RUNNING,
    finish_as: str | None = None,
    **runner_params: str,
) -> tuple[list[str], list[int], str | None]:
    """Deliver a ``complete`` status for a job in ``state`` owned by ``job_handler`` to a handler named ``server_name``.

    With ``finish_as``, put the job in that state like another session would, and deliver the status again.
    Returns the status updates acted on, the ids of the jobs wrapped, and the job's handler afterwards.
    """
    app = MockApp()
    app.config.server_name = server_name
    job = model.Job()
    job.handler = job_handler
    job.state = state
    app.model.session.add(job)
    app.model.session.commit()
    queue = _JobQueue(app.model.session)
    cast(Any, app).job_manager = SimpleNamespace(job_handler=SimpleNamespace(job_queue=queue))
    runner = PulsarMQJobRunner(app, 1, galaxy_url="https://galaxy.example.org", **runner_params)
    updates: list[str] = []
    cast(Any, runner)._job_state = lambda job, job_wrapper: job_wrapper
    cast(Any, runner)._save_final_status = lambda job_wrapper, full_status: None
    cast(Any, runner)._update_job_state_for_status = lambda job_state, status, full_status=None: updates.append(status)
    job_id = job.id
    deliver = runner._PulsarJobRunner__async_update  # type: ignore[attr-defined]
    full_status = {"job_id": str(job_id), "status": "complete"}
    deliver(full_status)
    if finish_as:
        app.model.session.execute(
            update(model.Job).where(model.Job.id == job_id).values(state=finish_as),
            execution_options={"synchronize_session": False},
        )
        deliver(full_status)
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


@pytest.mark.parametrize("state", [model.Job.states.OK, model.Job.states.ERROR])
def test_repeated_complete_update_for_finished_job_is_ignored(state):
    # Pulsar publishes the update again when Galaxy did not acknowledge it, possibly after handling it.
    updates, wrapped, handler = _deliver(
        "handler_1", "handler_0", state=state, amqp_url="amqp://guest:guest@localhost:5672//"
    )
    assert updates == []
    assert wrapped == []
    assert handler == "handler_0"


@pytest.mark.parametrize("state", [model.Job.states.OK, model.Job.states.ERROR])
def test_repeated_complete_update_is_ignored_once_another_session_finished_the_job(state):
    updates, wrapped, _ = _deliver(
        "handler_0", "handler_0", finish_as=state, amqp_url="amqp://guest:guest@localhost:5672//"
    )
    assert updates == ["complete"]
    assert len(wrapped) == 1


def test_complete_update_for_deleted_job_is_handled():
    updates, _, _ = _deliver(
        "handler_0", "handler_0", state=model.Job.states.DELETED, amqp_url="amqp://guest:guest@localhost:5672//"
    )
    assert updates == ["complete"]
