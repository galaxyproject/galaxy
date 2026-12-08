from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from galaxy.config.janitor import (
    JanitorConfig,
    load_janitor_config,
    REQUIRED_SETTINGS,
)

SCHEMA_PATH = Path(__file__).parents[3] / "lib" / "galaxy" / "config" / "schemas" / "config_schema.yml"


class _SchemaLoader(yaml.SafeLoader):
    """Loader that ignores the ``!include`` tags used elsewhere in the schema."""


_SchemaLoader.add_constructor("!include", lambda loader, node: None)


def _schema_mapping() -> dict[str, dict[str, Any]]:
    with open(SCHEMA_PATH) as f:
        schema = yaml.load(f, Loader=_SchemaLoader)
    return schema["mapping"]["galaxy"]["mapping"]["janitor"]["mapping"]


def _settings(**overrides) -> SimpleNamespace:
    values = {
        "enable_celery_tasks": True,
        "enable_notification_system": True,
        "smtp_server": "localhost:25",
        "error_email_to": "admin@example.org",
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _raw(**overrides) -> dict[str, Any]:
    return {"enable": True, "mode": "enforce", **overrides}


def test_schema_keys_match_model_fields():
    assert set(_schema_mapping()) == set(JanitorConfig.model_fields)


def test_defaults_match_schema():
    defaults = JanitorConfig()
    for key, spec in _schema_mapping().items():
        value = getattr(defaults, key)
        if "default" in spec:
            expected = spec["default"]
            assert value == expected, f"default of janitor.{key} differs from the schema"
            assert type(value) is type(expected) or str(value) == expected
        else:
            assert value in (None, [], ""), f"janitor.{key} has no schema default but model has {value!r}"


def test_schema_documents_every_key():
    for key, spec in _schema_mapping().items():
        assert spec.get("desc"), f"janitor.{key} has no description"
        assert "type" in spec


def test_empty_config_is_disabled_without_error():
    loaded = load_janitor_config(None, _settings())
    assert not loaded.enabled
    assert loaded.disabled_reason is None
    assert loaded.config == JanitorConfig()


@pytest.mark.parametrize(
    "overrides",
    [
        {"schedule": "not a cron"},
        {"schedule": "* * *"},
        {"mode": "delete_everything"},
        {"stale_days": 0},
        {"grace_days": 0},
        {"stale_days": -1},
        {"grace_days": -5},
        {"reminder_days": -1},
        {"purge_days": -1},
        {"reminder_days": 14, "grace_days": 14},
        {"reminder_days": 20, "grace_days": 14},
        {"bounced_email_retries": 0},
        {"closed_records_keep_days": 0},
        {"min_size": -1},
        {"unknown_key": 1},
        {"stale_days": "soon"},
    ],
)
def test_invalid_values_disable_the_janitor(overrides):
    loaded = load_janitor_config(_raw(**overrides), _settings())
    assert loaded.disabled_reason
    assert loaded.config.enable is False
    assert not loaded.enabled


def test_invalid_reason_names_the_key():
    loaded = load_janitor_config(_raw(stale_days=0), _settings())
    assert "stale_days" in loaded.disabled_reason


def test_unknown_key_reason_names_the_key():
    loaded = load_janitor_config(_raw(bogus=1), _settings())
    assert "bogus" in loaded.disabled_reason


def test_invalid_values_without_enable_do_not_raise():
    loaded = load_janitor_config({"stale_days": 0}, _settings())
    assert loaded.config.enable is False
    assert not loaded.enabled


@pytest.mark.parametrize("setting", REQUIRED_SETTINGS)
def test_each_missing_prerequisite_is_named(setting):
    loaded = load_janitor_config(_raw(), _settings(**{setting: False if setting != "smtp_server" else None}))
    assert loaded.disabled_reason
    assert setting in loaded.disabled_reason
    assert not loaded.enabled


def test_all_missing_prerequisites_are_named():
    settings = _settings(enable_celery_tasks=False, enable_notification_system=False, smtp_server=None)
    loaded = load_janitor_config(_raw(), settings)
    for setting in REQUIRED_SETTINGS:
        assert setting in loaded.disabled_reason
    assert not loaded.enabled


def test_prerequisites_absent_from_settings_object():
    loaded = load_janitor_config(_raw(), SimpleNamespace())
    for setting in REQUIRED_SETTINGS:
        assert setting in loaded.disabled_reason


def test_valid_config_is_enabled():
    loaded = load_janitor_config(_raw(stale_days=30, grace_days=10, reminder_days=3), _settings())
    assert loaded.enabled
    assert loaded.disabled_reason is None
    assert loaded.config.stale_days == 30
    assert loaded.config.grace_days == 10
    assert loaded.config.reminder_days == 3
    assert loaded.config.mode == "enforce"


def test_partial_config_gets_defaults():
    loaded = load_janitor_config({"enable": True}, _settings())
    assert loaded.enabled
    assert loaded.config.stale_days == 365
    assert loaded.config.mode == "dry_run"


def test_reminder_days_zero_disables_reminders_and_is_valid():
    loaded = load_janitor_config(_raw(reminder_days=0), _settings())
    assert loaded.enabled


def test_closed_records_keep_days_null_is_valid():
    loaded = load_janitor_config(_raw(closed_records_keep_days=None), _settings())
    assert loaded.enabled
    assert loaded.config.closed_records_keep_days is None


def test_yaml_string_is_parsed():
    raw = "enable: true\nmode: warn_only\nstale_days: 10\ngrace_days: 5\nreminder_days: 2\n"
    loaded = load_janitor_config(raw, _settings())
    assert loaded.enabled
    assert loaded.config.mode == "warn_only"
    assert loaded.config.stale_days == 10


def test_json_string_is_parsed():
    loaded = load_janitor_config('{"enable": true, "mode": "dry_run", "stale_days": 9}', _settings())
    assert loaded.enabled
    assert loaded.config.stale_days == 9


def test_unparseable_string_disables_without_raising():
    loaded = load_janitor_config("enable: [unclosed", _settings())
    assert loaded.disabled_reason
    assert not loaded.enabled


def test_non_map_value_disables_without_raising():
    loaded = load_janitor_config("- a\n- b\n", _settings())
    assert loaded.disabled_reason
    assert not loaded.enabled


def test_invalid_string_config_disables():
    loaded = load_janitor_config('{"enable": true, "stale_days": 0}', _settings())
    assert loaded.disabled_reason
    assert loaded.config.enable is False


def test_disabled_ignores_missing_prerequisites():
    settings = _settings(enable_celery_tasks=False, enable_notification_system=False, smtp_server=None)
    loaded = load_janitor_config({"enable": False, "mode": "enforce"}, settings)
    assert loaded.disabled_reason is None
    assert not loaded.enabled


def test_disabled_by_default_ignores_missing_prerequisites():
    loaded = load_janitor_config({}, SimpleNamespace())
    assert loaded.disabled_reason is None


def test_crontab_is_built_from_schedule():
    assert JanitorConfig(schedule="30 3 * * 2").crontab() is not None


def test_text_settings_are_stripped_and_blank_means_unset():
    config = JanitorConfig(notice_message="From **1 March**, histories go.\n", help_url="  ", exempt_group=" Keep ")
    assert config.notice_message == "From **1 March**, histories go."
    assert config.help_url is None
    assert config.exempt_group == "Keep"
