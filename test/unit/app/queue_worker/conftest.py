import os
import tempfile

import pytest

try:
    import psycopg
except ImportError:
    psycopg = None  # type: ignore[assignment, unused-ignore]

from galaxy.app_unittest_utils import galaxy_mock


def create_base_test(connection, amqp_type: str, amqp_connection: str | None = None):
    app = galaxy_mock.MockApp(database_connection=connection)
    app.config.database_connection = connection
    app.config.amqp_internal_connection = amqp_connection or f"sqlalchemy+{app.config.database_connection}"
    app.amqp_type = amqp_type
    return app


@pytest.fixture()
def sqlite_connection(request):
    with tempfile.NamedTemporaryFile() as temp:
        yield f"sqlite:////{temp.name}"


@pytest.fixture()
def sqlite_rabbitmq_app(sqlite_connection):
    def create_app():
        amqp_connection = os.environ.get("GALAXY_TEST_AMQP_INTERNAL_CONNECTION")
        return create_base_test(sqlite_connection, amqp_type="rabbitmq", amqp_connection=amqp_connection)

    return create_app


@pytest.fixture()
def sqlite_app(sqlite_connection):
    def create_app():
        return create_base_test(sqlite_connection, amqp_type="sqlite")

    return create_app


@pytest.fixture()
def sqlite_control_db_app(sqlite_connection, tmp_path):
    """App whose control queue is a sqlite file of its own, set up like Galaxy's default.

    The 0.5 s busy timeout, down from sqlite3's 5 s, makes lock waits fail fast.
    """
    control_db = tmp_path / "control.sqlite"
    amqp_connection = f"sqlalchemy+sqlite:///{control_db}?isolation_level=IMMEDIATE&timeout=0.5"

    def create_app():
        app = create_base_test(sqlite_connection, amqp_type="sqlite_control_db", amqp_connection=amqp_connection)
        app.control_db = control_db
        return app

    return create_app


@pytest.fixture()
def postgres_app(postgresql_proc):
    connection = f"postgresql+psycopg://{postgresql_proc.user}@{postgresql_proc.host}:{postgresql_proc.port}/"

    def create_app():
        return create_base_test(connection, amqp_type="postgres")

    return create_app


@pytest.fixture(params=["postgres_app", "sqlite_app", "sqlite_rabbitmq_app"])
def database_app(request):
    if request.param == "postgres_app":
        if not psycopg:
            pytest.skip("psycopg must be installed for postgresql_proc fixture")
    if request.param == "sqlite_rabbitmq_app":
        if not os.environ.get("GALAXY_TEST_AMQP_INTERNAL_CONNECTION"):
            pytest.skip("rabbitmq tests will be skipped if GALAXY_TEST_AMQP_INTERNAL_CONNECTION env var is unset")
    return request.getfixturevalue(request.param)
