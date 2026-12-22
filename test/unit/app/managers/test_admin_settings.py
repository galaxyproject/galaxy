from pathlib import Path
from types import SimpleNamespace
from typing import (
    Any,
    cast,
)

import pytest
import yaml

import galaxy.config
from galaxy.exceptions import (
    InternalServerError,
    ObjectNotFound,
    RequestParameterInvalidException,
)
from galaxy.managers.admin_extensions import AdminExtensionsManager
from galaxy.managers.admin_settings import (
    AdminSettingsManager,
    AdminSettingsRegistry,
    AdminSettingsStore,
    runner_module_name,
)
from galaxy.schema.admin_extensions import (
    AdminExtension,
    AdminSettingsPayload,
    AdminSettingsSchema,
)

PROVIDER = "galaxy.jobs.runners.util.gcp_batch.admin_settings:ADMIN_SETTINGS"
# Settings of a component that is not a job runner.
BANNER_SETTINGS = AdminSettingsSchema.model_validate(
    {
        "id": "banner",
        "title": "Banner",
        "settings": [
            {
                "key": "colour",
                "label": "Colour",
                "help": "Colour of the banner.",
                "options": [{"value": "blue", "label": "Blue"}, {"value": "red", "label": "Red"}],
                "default": "blue",
            }
        ],
    }
)
EXTENSION = AdminExtension.model_validate(
    {
        "id": "anvil",
        "section": "AnVIL",
        "items": [
            {"id": "docs", "type": "link", "title": "Docs", "url": "/docs"},
            {"id": "batch", "type": "settings", "title": "GCP Batch", "settings": "gcp_batch"},
            {"id": "banner", "type": "settings", "title": "Banner", "settings": "banner"},
        ],
    }
)


def make_store(tmp_path: Path) -> AdminSettingsStore:
    config = SimpleNamespace(admin_settings_file=str(tmp_path / "managed" / "admin_settings.yml"))
    return AdminSettingsStore(cast(Any, config))


def make_registry(tmp_path: Path, providers: dict[str, str] | None = None) -> AdminSettingsRegistry:
    if providers is None:
        providers = {"gcp_batch": PROVIDER, "banner": f"{__name__}:BANNER_SETTINGS"}
    path = tmp_path / "admin_settings_registry.yml"
    path.write_text(yaml.safe_dump(providers))
    return AdminSettingsRegistry(cast(Any, SimpleNamespace(admin_settings_registry_file=str(path))))


def make_manager(tmp_path: Path, runner_plugins: list[dict[str, Any]] | None = None) -> AdminSettingsManager:
    if runner_plugins is None:
        runner_plugins = [{"id": "gcp_batch", "load": "galaxy.jobs.runners.gcp_batch:GoogleCloudBatchJobRunner"}]
    extensions_manager = cast(AdminExtensionsManager, SimpleNamespace(extensions=[EXTENSION]))
    job_config = cast(Any, SimpleNamespace(runner_plugins=runner_plugins))
    return AdminSettingsManager(extensions_manager, make_registry(tmp_path), make_store(tmp_path), job_config)


def saved(tmp_path: Path) -> Any:
    return yaml.safe_load((tmp_path / "managed" / "admin_settings.yml").read_text())


def test_store_has_no_override_before_anything_is_saved(tmp_path: Path):
    assert make_store(tmp_path).get("gcp_batch", "gpu_type") is None


def test_store_saves_only_the_given_override(tmp_path: Path):
    store = make_store(tmp_path)

    store.update("gcp_batch", {"gpu_type": "t4"})

    assert saved(tmp_path) == {"gcp_batch": {"gpu_type": "t4"}}
    assert store.get("gcp_batch", "gpu_type") == "t4"


def test_store_sees_overrides_written_by_another_store(tmp_path: Path):
    make_store(tmp_path).update("gcp_batch", {"gpu_type": "t4"})

    assert make_store(tmp_path).get("gcp_batch", "gpu_type") == "t4"


def test_store_removes_override_and_empty_section_on_none(tmp_path: Path):
    store = make_store(tmp_path)
    store.update("gcp_batch", {"gpu_type": "t4"})
    store.update("other", {"key": "value"})

    store.update("gcp_batch", {"gpu_type": None})

    assert saved(tmp_path) == {"other": {"key": "value"}}
    assert store.get("gcp_batch", "gpu_type") is None


def test_store_keeps_other_keys_when_updating_one(tmp_path: Path):
    store = make_store(tmp_path)
    store.update("gcp_batch", {"gpu_type": "t4", "other": "x"})

    store.update("gcp_batch", {"gpu_type": "a100"})

    assert saved(tmp_path) == {"gcp_batch": {"gpu_type": "a100", "other": "x"}}


def test_store_get_treats_malformed_file_as_no_override(tmp_path: Path):
    store = make_store(tmp_path)
    (tmp_path / "managed").mkdir()
    (tmp_path / "managed" / "admin_settings.yml").write_text("- not\n- a mapping\n")

    assert store.get("gcp_batch", "gpu_type") is None


def test_store_update_refuses_to_overwrite_malformed_file(tmp_path: Path):
    store = make_store(tmp_path)
    (tmp_path / "managed").mkdir()
    path = tmp_path / "managed" / "admin_settings.yml"
    path.write_text("gcp_batch: [unclosed\n")

    with pytest.raises(InternalServerError):
        store.update("gcp_batch", {"gpu_type": "t4"})

    assert path.read_text() == "gcp_batch: [unclosed\n"


@pytest.mark.parametrize(
    "load,expected",
    [
        ("gcp_batch", "galaxy.jobs.runners.gcp_batch"),
        ("galaxy.jobs.runners.gcp_batch:GoogleCloudBatchJobRunner", "galaxy.jobs.runners.gcp_batch"),
        ("my_package.runner:Runner", "my_package.runner"),
        ("my_package.runner", "my_package.runner"),
    ],
)
def test_runner_module_name(load: str, expected: str):
    assert runner_module_name(load) == expected


def test_registry_returns_settings_listed_in_its_file(tmp_path: Path):
    schema = make_registry(tmp_path).get("gcp_batch")

    assert schema.id == "gcp_batch"
    assert [option.value for option in schema.settings[0].options] == ["t4", "l4", "a100"]


def test_shipped_registry_lists_settings_that_load():
    sample = Path(galaxy.config.__file__).parent / "sample" / "admin_settings_registry.yml.sample"
    registry = AdminSettingsRegistry(cast(Any, SimpleNamespace(admin_settings_registry_file=str(sample))))

    names = list(yaml.safe_load(sample.read_text()))

    assert "gcp_batch" in names
    assert [registry.get(name).id for name in names] == names


def test_registry_has_no_settings_under_a_name_its_file_does_not_list(tmp_path: Path):
    with pytest.raises(ObjectNotFound):
        make_registry(tmp_path).get("missing")


def test_registry_has_no_settings_without_a_file(tmp_path: Path):
    registry = AdminSettingsRegistry(
        cast(Any, SimpleNamespace(admin_settings_registry_file=str(tmp_path / "none.yml")))
    )

    with pytest.raises(ObjectNotFound):
        registry.get("gcp_batch")


def test_registry_sees_entries_added_to_its_file_without_restart(tmp_path: Path):
    registry = make_registry(tmp_path, {})
    with pytest.raises(ObjectNotFound):
        registry.get("gcp_batch")

    make_registry(tmp_path, {"gcp_batch": PROVIDER})

    assert registry.get("gcp_batch").id == "gcp_batch"


@pytest.mark.parametrize(
    "provider",
    [
        "galaxy.no_such_module:ADMIN_SETTINGS",
        "galaxy.jobs.runners.util.gcp_batch.admin_settings:MISSING",
        "galaxy.jobs.runners.util.gcp_batch.admin_settings:GPU_TYPE_LABELS",
        # Settings listed under a name that is not their id.
        PROVIDER,
        # Not a Python object reference.
        "os:system()",
    ],
)
def test_registry_rejects_settings_it_cannot_load(tmp_path: Path, provider: str):
    with pytest.raises(InternalServerError):
        make_registry(tmp_path, {"other": provider}).get("other")


def test_registry_rejects_malformed_file(tmp_path: Path):
    registry = make_registry(tmp_path)
    (tmp_path / "admin_settings_registry.yml").write_text("gcp_batch: [unclosed\n")

    with pytest.raises(InternalServerError):
        registry.get("gcp_batch")


def test_form_shows_default_as_configured_value_without_override(tmp_path: Path):
    form = make_manager(tmp_path).get_form("anvil", "batch")

    assert form.id == "gcp_batch"
    setting = form.settings[0]
    assert setting.key == "gpu_type"
    assert setting.override is None
    assert [(c.runner_id, c.value) for c in setting.configured_values or []] == [("gcp_batch", "l4")]


def test_form_shows_configured_value_of_each_matching_runner(tmp_path: Path):
    manager = make_manager(
        tmp_path,
        [
            {"id": "local", "load": "local"},
            {"id": "batch_a", "load": "gcp_batch", "kwds": {"gpu_type": "t4"}},
            {"id": "batch_b", "load": "galaxy.jobs.runners.gcp_batch:GoogleCloudBatchJobRunner", "kwds": {}},
        ],
    )

    setting = manager.get_form("anvil", "batch").settings[0]

    assert [(c.runner_id, c.value) for c in setting.configured_values or []] == [("batch_a", "t4"), ("batch_b", "l4")]


def test_form_has_no_configured_values_for_settings_no_job_runner_reads(tmp_path: Path):
    setting = make_manager(tmp_path).get_form("anvil", "banner").settings[0]

    assert setting.configured_values is None
    assert setting.default == "blue"


def test_update_saves_override_for_settings_no_job_runner_reads(tmp_path: Path):
    form = make_manager(tmp_path).update("anvil", "banner", AdminSettingsPayload(values={"colour": "red"}))

    assert form.settings[0].override == "red"
    assert saved(tmp_path) == {"banner": {"colour": "red"}}


def test_update_saves_override_and_returns_it(tmp_path: Path):
    manager = make_manager(tmp_path)

    form = manager.update("anvil", "batch", AdminSettingsPayload(values={"gpu_type": "a100"}))

    assert form.settings[0].override == "a100"
    assert saved(tmp_path) == {"gcp_batch": {"gpu_type": "a100"}}


def test_update_with_null_restores_configured_value(tmp_path: Path):
    manager = make_manager(tmp_path)
    manager.update("anvil", "batch", AdminSettingsPayload(values={"gpu_type": "a100"}))

    form = manager.update("anvil", "batch", AdminSettingsPayload(values={"gpu_type": None}))

    assert form.settings[0].override is None
    assert saved(tmp_path) in (None, {})


def test_update_with_no_values_writes_nothing(tmp_path: Path):
    manager = make_manager(tmp_path)

    manager.update("anvil", "batch", AdminSettingsPayload(values={}))

    assert saved(tmp_path) in (None, {})


@pytest.mark.parametrize("values", [{"gpu_type": "v100"}, {"unknown": "l4"}, {"gpu_type": "t4", "unknown": "l4"}])
def test_update_rejects_undeclared_keys_and_values_without_saving(tmp_path: Path, values: dict[str, str | None]):
    manager = make_manager(tmp_path)

    with pytest.raises(RequestParameterInvalidException):
        manager.update("anvil", "batch", AdminSettingsPayload(values=values))

    assert not (tmp_path / "managed" / "admin_settings.yml").exists()


def test_form_hides_saved_override_the_schema_no_longer_accepts(tmp_path: Path):
    manager = make_manager(tmp_path)
    make_store(tmp_path).update("gcp_batch", {"gpu_type": "k80"})

    assert manager.get_form("anvil", "batch").settings[0].override is None


@pytest.mark.parametrize("extension_id,item_id", [("anvil", "docs"), ("anvil", "missing"), ("missing", "batch")])
def test_form_not_found_for_anything_but_a_settings_item(tmp_path: Path, extension_id: str, item_id: str):
    with pytest.raises(ObjectNotFound):
        make_manager(tmp_path).get_form(extension_id, item_id)
