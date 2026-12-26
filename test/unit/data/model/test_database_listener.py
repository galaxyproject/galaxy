import threading
import time
import uuid

import pytest
from sqlalchemy import (
    create_engine,
    func,
    select,
)

from galaxy.model.database_listener import (
    DatabaseChangeListener,
    HistoryUpdateWatch,
    POLL_SECONDS,
)
from galaxy.model.triggers.update_audit_table import NOTIFY_CHANNEL as HISTORY_UPDATE_CHANNEL
from galaxy.model.unittest_utils.model_testing_utils import (
    create_and_drop_database,
    disposing_engine,
    requires_postgres,
    unique_postgres_url,
)


class Received:
    def __init__(self) -> None:
        self.payloads: set[str] = set()
        self.event = threading.Event()

    def __call__(self, payload: str) -> None:
        self.payloads.add(payload)
        self.event.set()


def wait_until_listening(listener: DatabaseChangeListener) -> None:
    deadline = time.monotonic() + 10
    while not listener.listening:
        assert time.monotonic() < deadline, "listener did not connect"
        time.sleep(0.01)


@pytest.fixture(scope="module")
def engine():
    url = unique_postgres_url()
    with create_and_drop_database(url), disposing_engine(url) as engine:
        yield engine


@pytest.fixture
def channel() -> str:
    return f"galaxy_test_{uuid.uuid4().hex}"


@requires_postgres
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
        deadline = time.monotonic() + 5
        while received.payloads != {"1", "2"}:
            assert time.monotonic() < deadline, f"received only {received.payloads}"
            time.sleep(0.01)
    finally:
        listener.shutdown()


@requires_postgres
def test_notification_is_passed_on_before_poll_ends(engine, channel):
    listener = DatabaseChangeListener(engine)
    received = Received()
    listener.subscribe(channel, received)
    listener.start()
    try:
        wait_until_listening(listener)
        # The second notification follows the first immediately, so almost a whole poll is left when it arrives.
        for payload in ("1", "2"):
            received.event.clear()
            with engine.begin() as connection:
                connection.execute(select(func.pg_notify(channel, payload)))
            assert received.event.wait(POLL_SECONDS / 2)
    finally:
        listener.shutdown()


@requires_postgres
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


@requires_postgres
def test_history_update_watch_wakes_only_for_watched_histories(engine):
    listener = DatabaseChangeListener(engine)
    woken = threading.Event()
    watch = HistoryUpdateWatch(listener, woken.set)
    watch.watch([5, None])
    listener.start()
    try:
        wait_until_listening(listener)
        assert watch.active
        with engine.begin() as connection:
            connection.execute(select(func.pg_notify(HISTORY_UPDATE_CHANNEL, "7")))
        assert not woken.wait(0.5)
        with engine.begin() as connection:
            connection.execute(select(func.pg_notify(HISTORY_UPDATE_CHANNEL, "5")))
        assert woken.wait(5)
        assert watch.take_updated() == {5}
        assert watch.take_updated() == set()
    finally:
        listener.shutdown()


def test_does_nothing_on_sqlite(channel):
    listener = DatabaseChangeListener(create_engine("sqlite:///:memory:"))
    listener.subscribe(channel, Received())
    listener.start()
    assert not listener.enabled
    assert not listener.listening
    listener.shutdown()
