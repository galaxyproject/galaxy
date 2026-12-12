import pytest

from galaxy.queues import connection_from_url
from galaxy.queues.sqlalchemy_transport import Transport


@pytest.mark.parametrize(
    "database_url",
    [
        "postgresql+psycopg://galaxy:secret@db.example.org:5432/galaxy",
        "sqlite:////srv/galaxy/database/control.sqlite?isolation_level=IMMEDIATE",
    ],
)
def test_sqlalchemy_url_uses_galaxy_transport(database_url):
    connection = connection_from_url(f"sqlalchemy+{database_url}")
    clone = connection.clone()
    try:
        for conn in (connection, clone):
            assert conn.get_transport_cls() is Transport
            assert conn.hostname == database_url
    finally:
        clone.release()
        connection.release()
