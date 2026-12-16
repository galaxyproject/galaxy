from galaxy.config import get_database_engine_options
from galaxy_test.driver.driver_util import database_engine_option_conf
from tool_shed.webapp.model.migrations import verify_database


def test_verify_database_accepts_the_sqlite_test_engine_options(tmp_path):
    # The tool shed functional tests run on PostgreSQL in CI, so nothing else starts a
    # tool shed with the engine options its tests use on SQLite.
    url = f"sqlite:///{tmp_path / 'tool_shed.sqlite'}"
    verify_database(url, get_database_engine_options(database_engine_option_conf(url)))
