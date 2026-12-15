from sqlalchemy import text
from sqlalchemy.pool import (
    NullPool,
    QueuePool,
)

from galaxy.model.orm.engine_factory import (
    build_engine,
    set_sqlite_connect_args,
)

SQLITE_URL = "sqlite://foo.db"
NON_SQLITE_URL = "foo://foo.db"


class TestSetSqliteConnectArgs:
    def test_engine_options_empty(self):
        engine_options = {}  # type: ignore[var-annotated]
        set_sqlite_connect_args(engine_options, SQLITE_URL)
        assert engine_options == {"connect_args": {"check_same_thread": False}}

    def test_update_nonempty_engine_options(self):
        engine_options = {"foo": "some foo"}
        set_sqlite_connect_args(engine_options, SQLITE_URL)
        assert len(engine_options) == 2
        assert engine_options["foo"] == "some foo"
        assert engine_options["connect_args"] == {"check_same_thread": False}  # type: ignore[comparison-overlap]

    def test_overwrite_connect_args(self):
        engine_options = {"foo": "some foo", "connect_args": {"check_same_thread": True}}
        set_sqlite_connect_args(engine_options, SQLITE_URL)
        assert len(engine_options) == 2
        assert engine_options["foo"] == "some foo"
        assert engine_options["connect_args"] == {"check_same_thread": False}

    def test_update_nonempty_connect_args(self):
        engine_options = {"foo": "some foo", "connect_args": {"bar": "some bar"}}
        set_sqlite_connect_args(engine_options, SQLITE_URL)
        assert len(engine_options) == 2
        assert engine_options["foo"] == "some foo"
        assert len(engine_options["connect_args"]) == 2
        assert engine_options["connect_args"]["check_same_thread"] is False  # type: ignore[index]
        assert engine_options["connect_args"]["bar"] == "some bar"  # type: ignore[index]


class TestBuildSqliteEngine:
    def test_file_database_is_not_pooled_by_default(self, tmp_path):
        engine = build_engine(f"sqlite:///{tmp_path / 'galaxy.sqlite'}")
        assert isinstance(engine.pool, NullPool)

    def test_pool_and_pragmas(self, tmp_path):
        engine_options = {"pool_size": 2, "max_overflow": -1, "sqlite_pragmas": "synchronous=OFF; cache_size=-4000"}
        engine = build_engine(f"sqlite:///{tmp_path / 'galaxy.sqlite'}", engine_options)
        assert isinstance(engine.pool, QueuePool)
        with engine.connect() as connection:
            assert connection.execute(text("PRAGMA synchronous")).scalar() == 0
            assert connection.execute(text("PRAGMA cache_size")).scalar() == -4000
        # The caller's options are left alone.
        assert "sqlite_pragmas" in engine_options
