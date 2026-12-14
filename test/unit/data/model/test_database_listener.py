import os
import threading
import time
import uuid

import pytest
from sqlalchemy import (
    create_engine,
    func,
    select,
)

from galaxy.model.database_listener import DatabaseChangeListener

POSTGRES_URL = os.environ.get("GALAXY_TEST_CONNECT_POSTGRES_URI")
skip_unless_postgres = pytest.mark.skipif(not POSTGRES_URL, reason="GALAXY_TEST_CONNECT_POSTGRES_URI not set")


class Received:
    def __init__(self) -> None:
        self.payloads: set[str] = set()
        self.event = threading.Event()

    def __call__(self, payloads: set[str]) -> None:
        self.payloads |= payloads
        self.event.set()


def wait_until_listening(listener: DatabaseChangeListener) -> None:
    deadline = time.monotonic() + 10
    while not listener.listening:
        assert time.monotonic() < deadline, "listener did not connect"
        time.sleep(0.01)


@pytest.fixture
def engine():
    assert POSTGRES_URL
    engine = create_engine(POSTGRES_URL)
    yield engine
    engine.dispose()


@pytest.fixture
def channel() -> str:
    return f"galaxy_test_{uuid.uuid4().hex}"


@skip_unless_postgres
def test_notification_arrives_when_transaction_commits(engine, channel):
    listener = DatabaseChangeListener(engine)
    received = Received()
    listener.subscribe(channel, received)
    listener.start()
    try:
        wait_until_listening(listener)
        with engine.connect() as connection:
            connection.execute(select(func.pg_notify(channel, "1")))
            connection.execute(select(func.pg_notify(channel, "2")))
            assert not received.event.wait(0.5)
            connection.commit()
        assert received.event.wait(5)
        assert received.payloads == {"1", "2"}
    finally:
        listener.shutdown()


@skip_unless_postgres
def test_subscribe_after_start(engine, channel):
    listener = DatabaseChangeListener(engine)
    listener.start()
    received = Received()
    listener.subscribe(channel, received)
    try:
        wait_until_listening(listener)
        with engine.begin() as connection:
            connection.execute(select(func.pg_notify(channel, "payload")))
        assert received.event.wait(5)
        assert received.payloads == {"payload"}
    finally:
        listener.shutdown()


def test_does_nothing_on_sqlite(channel):
    listener = DatabaseChangeListener(create_engine("sqlite:///:memory:"))
    listener.subscribe(channel, Received())
    listener.start()
    assert not listener.enabled
    assert not listener.listening
    listener.shutdown()
