"""Only the owning handler acts on a status update that pulsar-relay delivers to every handler."""

from types import SimpleNamespace
from typing import (
    Any,
    cast,
)

from galaxy import model
from galaxy.jobs.runners.pulsar import PulsarMQJobRunner


def _runner(server_name: str, **runner_params: str) -> PulsarMQJobRunner:
    runner = object.__new__(PulsarMQJobRunner)
    runner.app = cast(Any, SimpleNamespace(config=SimpleNamespace(server_name=server_name)))
    runner.runner_params = cast(Any, runner_params)
    return runner


def _job(handler: str) -> model.Job:
    job = model.Job()
    job.handler = handler
    return job


def test_relay_update_is_left_to_the_owning_handler():
    assert _runner("handler_1", relay_url="https://relay.example.org")._ignores_update_for(_job("handler_0"))


def test_relay_update_is_handled_by_the_owning_handler():
    assert not _runner("handler_0", relay_url="https://relay.example.org")._ignores_update_for(_job("handler_0"))


def test_amqp_update_is_handled_by_whichever_handler_receives_it():
    runner = _runner("handler_1", amqp_url="amqp://guest:guest@localhost:5672//")
    assert not runner._ignores_update_for(_job("handler_0"))
