from galaxy.config import get_database_engine_options
from galaxy_test.driver.driver_util import database_conf
from tool_shed.webapp.model.migrations import verify_database


def test_verify_database_accepts_the_sqlite_test_database_config(tmp_path, monkeypatch):
    # The tool shed functional tests run on PostgreSQL in CI. Without these variables they
    # fall back to SQLite, with engine options that only Galaxy's build_engine understands.
    monkeypatch.delenv("TOOL_SHED_TEST_DBURI", raising=False)
    monkeypatch.delenv("TOOL_SHED_TEST_DB_TEMPLATE", raising=False)
    config = database_conf(str(tmp_path), prefix="TOOL_SHED")
    assert config["database_connection"].startswith("sqlite://")

    verify_database(config["database_connection"], get_database_engine_options(config))
