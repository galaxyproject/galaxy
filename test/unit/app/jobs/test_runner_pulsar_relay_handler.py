"""Only the owning handler acts on a status update that pulsar-relay delivers to every handler."""

from types import SimpleNamespace

from galaxy.jobs.runners.pulsar import PulsarMQJobRunner


def _runner(server_name: str, **runner_params) -> PulsarMQJobRunner:
    runner = object.__new__(PulsarMQJobRunner)
    runner.app = SimpleNamespace(config=SimpleNamespace(server_name=server_name))
    runner.runner_params = runner_params
    return runner


def test_relay_update_is_left_to_the_owning_handler():
    job = SimpleNamespace(handler="handler_0")
    assert _runner("handler_1", relay_url="https://relay.example.org")._ignores_update_for(job)


def test_relay_update_is_handled_by_the_owning_handler():
    job = SimpleNamespace(handler="handler_0")
    assert not _runner("handler_0", relay_url="https://relay.example.org")._ignores_update_for(job)


def test_amqp_update_is_handled_by_whichever_handler_receives_it():
    job = SimpleNamespace(handler="handler_0")
    assert not _runner("handler_1", amqp_url="amqp://guest:guest@localhost:5672//")._ignores_update_for(job)
