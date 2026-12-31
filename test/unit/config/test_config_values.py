import logging
import os

import pytest

from galaxy import config
from galaxy.config import DEFAULT_EMAIL_FROM_LOCAL_PART
from galaxy.exceptions import ConfigurationError


@pytest.fixture()
def appconfig():
    return config.GalaxyAppConfiguration(override_tempdir=False)


def test_root(appconfig):
    assert appconfig.root == os.path.abspath(".")


def test_user_toolbox_filters_default_to_empty(appconfig):
    assert appconfig.user_tool_filters == []
    assert appconfig.user_tool_section_filters == []
    assert appconfig.user_tool_label_filters == []
    assert not appconfig.has_user_tool_filters


@pytest.mark.parametrize("option", ["user_tool_filters", "user_tool_section_filters", "user_tool_label_filters"])
def test_user_toolbox_filters_preserve_configured_entries(option):
    appconfig = config.GalaxyAppConfiguration(override_tempdir=False, **{option: "custom:first, custom:second"})
    assert getattr(appconfig, option) == ["custom:first", "custom:second"]
    assert appconfig.has_user_tool_filters


def test_common_base_config(appconfig):
    assert appconfig.shed_tools_dir == os.path.join(appconfig.data_dir, "shed_tools")
    assert (
        appconfig.tool_source_database_connection
        == f"sqlite:///{os.path.join(appconfig.data_dir, 'tool_sources.sqlite')}"
    )
    expected_path = os.path.join(os.path.dirname(config.__file__), "sample")
    assert appconfig.sample_config_dir == expected_path
    assert os.path.isfile(os.path.join(appconfig.sample_config_dir, "job_conf.xml.sample_advanced"))


def test_base_config_if_running_from_source(monkeypatch):
    # Simulated condition: running from source, config_file is None.
    monkeypatch.setattr(config, "running_from_source", True)
    appconfig = config.GalaxyAppConfiguration(override_tempdir=False)
    assert not appconfig.config_file
    assert appconfig.config_dir == os.path.join(appconfig.root, "config")
    assert appconfig.data_dir == os.path.join(appconfig.root, "database")
    assert appconfig.managed_config_dir == appconfig.config_dir


def test_base_config_if_running_not_from_source(monkeypatch):
    # Simulated condition: running not from source, config_file is None.
    monkeypatch.setattr(config, "running_from_source", False)
    appconfig = config.GalaxyAppConfiguration(override_tempdir=False)
    assert not appconfig.config_file
    assert appconfig.config_dir == os.getcwd()
    assert appconfig.data_dir == os.path.join(appconfig.config_dir, "data")
    assert appconfig.managed_config_dir == os.path.join(appconfig.data_dir, "config")


def test_subdomain_switcher_defaults_to_empty_list():
    appconfig = config.GalaxyAppConfiguration(override_tempdir=False)

    assert appconfig.subdomain_switcher == []


def test_subdomain_switcher_preserves_configured_entries():
    sites = [
        {"label": "Base site", "url": "https://usegalaxy.example.org"},
        {"label": "Single Cell Omics", "url": "https://singlecell.usegalaxy.example.org/"},
    ]

    appconfig = config.GalaxyAppConfiguration(override_tempdir=False, subdomain_switcher=sites)

    assert appconfig.subdomain_switcher == sites


def test_another_galaxy_servers_default_to_usegalaxy_sites():
    appconfig = config.GalaxyAppConfiguration(override_tempdir=False)

    assert appconfig.another_galaxy_servers == [
        {"label": "usegalaxy.eu", "url": "https://usegalaxy.eu"},
        {"label": "usegalaxy.org", "url": "https://usegalaxy.org"},
        {"label": "usegalaxy.org.au", "url": "https://usegalaxy.org.au"},
    ]


def test_another_galaxy_servers_preserves_configured_entries():
    servers = [
        {"label": "Local Galaxy", "url": "https://galaxy.example.org/galaxy/"},
        {"label": "Dev", "url": "http://localhost:8080"},
    ]

    appconfig = config.GalaxyAppConfiguration(override_tempdir=False, another_galaxy_servers=servers)

    assert appconfig.another_galaxy_servers == servers


def test_assign_email_from(monkeypatch):
    appconfig = config.GalaxyAppConfiguration(
        override_tempdir=False, galaxy_infrastructure_url="http://myhost:8080/galaxy/"
    )
    assert appconfig.email_from == f"{DEFAULT_EMAIL_FROM_LOCAL_PART}@myhost"


@pytest.mark.parametrize("bracket", ["[", "]"])
def test_error_if_database_connection_contains_brackets(bracket):
    uri = f"dbscheme://user:pass{bracket}word@host/db"

    with pytest.raises(ConfigurationError):
        config.GalaxyAppConfiguration(override_tempdir=False, database_connection=uri)

    with pytest.raises(ConfigurationError):
        config.GalaxyAppConfiguration(override_tempdir=False, install_database_connection=uri)

    with pytest.raises(ConfigurationError):
        config.GalaxyAppConfiguration(override_tempdir=False, tool_source_database_connection=uri)

    with pytest.raises(ConfigurationError):
        config.GalaxyAppConfiguration(override_tempdir=False, amqp_internal_connection=uri)


def test_error_if_interactivetoolsproxy_map_matches_other_database_connections():
    """
    The setting `interactivetoolsproxy_map` allows storing the session map in a
    database supported by SQLAlchemy. This database must be different from the Galaxy database
    and the tool shed database.

    Motivation for this constraint:
    https://github.com/galaxyproject/galaxy/pull/18481#issuecomment-2218493956
    """
    database_connection = "dbscheme://user:password@host/db"
    install_database_connection = "dbscheme://user:password@host/install_db"
    settings = dict(
        override_tempdir=False,
        database_connection=database_connection,
        install_database_connection=install_database_connection,
    )

    with pytest.raises(ConfigurationError):
        # interactivetoolsproxy_map matches database_connection
        config.GalaxyAppConfiguration(
            **settings,
            interactivetoolsproxy_map=database_connection,
        )

    with pytest.raises(ConfigurationError):
        # interactivetoolsproxy_map matches install_database_connection
        config.GalaxyAppConfiguration(
            **settings,
            interactivetoolsproxy_map=install_database_connection,
        )

    # interactivetoolsproxy_map differs from database_connection, install_database_connection
    config.GalaxyAppConfiguration(
        **settings,
        interactivetoolsproxy_map="dbscheme://user:password@host/gxitproxy",
    )


class TestIsFetchWithCeleryEnabled:
    def test_disabled_if_celery_disabled(self, appconfig):
        appconfig.enable_celery_tasks = False
        assert not appconfig.is_fetch_with_celery_enabled()

    def test_enabled_if_no_celeryconf(self, appconfig):
        appconfig.enable_celery_tasks = True
        appconfig.celery_conf = None
        assert appconfig.is_fetch_with_celery_enabled()

    def test_enabled_if_no_task_routes_key(self, appconfig):
        appconfig.enable_celery_tasks = True
        appconfig.celery_conf = {"some-other-key": 1}
        assert appconfig.is_fetch_with_celery_enabled()

    def test_enabled_if_task_routes_empty(self, appconfig):
        appconfig.enable_celery_tasks = True
        appconfig.celery_conf["task_routes"] = None
        assert appconfig.is_fetch_with_celery_enabled()

    def test_enabled_if_no_route_key(self, appconfig):
        appconfig.enable_celery_tasks = True
        appconfig.celery_conf["task_routes"] = {"some-other-route": 1}
        assert appconfig.is_fetch_with_celery_enabled()

    def test_enabled_if_no_route(self, appconfig):
        appconfig.enable_celery_tasks = True
        appconfig.celery_conf["task_routes"]["galaxy.fetch_data"] = None
        assert appconfig.is_fetch_with_celery_enabled()

    def test_enabled_if_has_route(self, appconfig):
        appconfig.enable_celery_tasks = True
        appconfig.celery_conf["task_routes"]["galaxy.fetch_data"] = "my_route"
        assert appconfig.is_fetch_with_celery_enabled()

    def test_disabled_if_disabled_flag(self, appconfig):
        appconfig.enable_celery_tasks = True
        appconfig.celery_conf["task_routes"]["galaxy.fetch_data"] = config.DISABLED_FLAG
        assert not appconfig.is_fetch_with_celery_enabled()


def _checked_config(tmp_path, **kwargs):
    appconfig = config.GalaxyAppConfiguration(
        override_tempdir=False, data_dir=str(tmp_path / "data"), config_dir=str(tmp_path / "config"), **kwargs
    )
    appconfig.check()
    return appconfig


def test_check_warns_about_default_id_secret(tmp_path, caplog):
    with caplog.at_level(logging.WARNING, logger="galaxy.config"):
        appconfig = _checked_config(tmp_path)
    assert "The id_secret option is not set" in caplog.text
    assert appconfig.id_secret_is_default


def test_check_accepts_configured_id_secret(tmp_path, caplog):
    with caplog.at_level(logging.WARNING, logger="galaxy.config"):
        appconfig = _checked_config(tmp_path, id_secret="a secret of this instance")
    assert "id_secret" not in caplog.text
    assert not appconfig.id_secret_is_default
