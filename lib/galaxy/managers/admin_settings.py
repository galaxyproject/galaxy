"""Settings that administrators override from the Admin panel."""

import importlib
import logging
import os
import tempfile
import threading

import yaml
from pydantic import (
    TypeAdapter,
    ValidationError,
)

from galaxy.config import GalaxyAppConfiguration
from galaxy.exceptions import (
    InternalServerError,
    ObjectNotFound,
    RequestParameterInvalidException,
)
from galaxy.jobs import JobConfiguration
from galaxy.managers.admin_extensions import AdminExtensionsManager
from galaxy.schema.admin_extensions import (
    AdminExtensionSettingsItem,
    AdminSettingConfiguredValue,
    AdminSettingsForm,
    AdminSettingsPayload,
    AdminSettingsSchema,
    AdminSettingState,
    IdentifierStr,
    ObjectReferenceStr,
)

log = logging.getLogger(__name__)

RUNNERS_PACKAGE = "galaxy.jobs.runners"

Overrides = dict[str, dict[str, str]]
_PROVIDERS: TypeAdapter[dict[str, str]] = TypeAdapter(dict[IdentifierStr, ObjectReferenceStr])


class AdminSettingsStore:
    """The overrides saved from the Admin panel, kept in a YAML file.

    The file holds only values an administrator chose, grouped by schema id. A
    setting without an entry follows the configuration. Every read goes to the
    file, so a change made by one Galaxy process is seen by the others.
    """

    def __init__(self, config: GalaxyAppConfiguration) -> None:
        self._path: str = config.admin_settings_file
        self._write_lock = threading.Lock()

    def get(self, schema_id: str, key: str) -> str | None:
        """Return the override saved for a setting, or None if there is none.

        A file that cannot be read or parsed counts as having no overrides.
        """
        try:
            return self._load().get(schema_id, {}).get(key)
        except InternalServerError:
            log.exception("Ignoring the Admin panel settings in %s", self._path)
            return None

    def get_all(self, schema_id: str) -> dict[str, str]:
        """Return every override saved under a schema id.

        :raises InternalServerError: if the file cannot be read or parsed.
        """
        return dict(self._load().get(schema_id, {}))

    def update(self, schema_id: str, values: dict[str, str | None]) -> None:
        """Save overrides for a schema; a None value removes that override.

        :raises InternalServerError: if the file cannot be read, parsed or written.
        """
        with self._write_lock:
            overrides = self._load()
            section = overrides.setdefault(schema_id, {})
            for key, value in values.items():
                if value is None:
                    section.pop(key, None)
                else:
                    section[key] = value
            if not section:
                del overrides[schema_id]
            self._save(overrides)

    def _load(self) -> Overrides:
        try:
            with open(self._path) as fh:
                raw = yaml.safe_load(fh)
        except FileNotFoundError:
            return {}
        except (OSError, yaml.YAMLError) as e:
            raise InternalServerError(f"Cannot read Admin panel settings from {self._path}: {e}")
        if raw is None:
            return {}
        if not isinstance(raw, dict) or not all(isinstance(section, dict) for section in raw.values()):
            raise InternalServerError(f"Admin panel settings in {self._path} are not a mapping of mappings.")
        return {
            str(schema_id): {str(key): str(value) for key, value in section.items()}
            for schema_id, section in raw.items()
        }

    def _save(self, overrides: Overrides) -> None:
        directory = os.path.dirname(self._path)
        try:
            os.makedirs(directory, exist_ok=True)
            # Readers in other processes must never see a partly written file.
            fd, temp_path = tempfile.mkstemp(dir=directory, prefix=".admin_settings.")
            try:
                with os.fdopen(fd, "w") as fh:
                    yaml.safe_dump(overrides, fh, default_flow_style=False)
                os.chmod(temp_path, 0o644)
                os.replace(temp_path, self._path)
            except BaseException:
                os.unlink(temp_path)
                raise
        except OSError as e:
            raise InternalServerError(f"Cannot write Admin panel settings to {self._path}: {e}")


class AdminSettingsRegistry:
    """The settings schemas that can be shown in the Admin panel, by name.

    The names and where each schema is declared come from the YAML file set as
    ``admin_settings_registry_file``. A schema is imported when it is asked for,
    so a process only loads the components whose settings it shows.
    """

    def __init__(self, config: GalaxyAppConfiguration) -> None:
        self._path: str = config.admin_settings_registry_file

    def get(self, name: str) -> AdminSettingsSchema:
        """Return the settings schema registered as ``name``.

        :raises ObjectNotFound: if no settings are registered under that name.
        :raises InternalServerError: if the registry file cannot be read, or the
            schema cannot be imported, is not an ``AdminSettingsSchema`` or has
            a different id than its name.
        """
        provider = self._providers().get(name)
        if provider is None:
            raise ObjectNotFound(f"No settings are registered as '{name}' in {self._path}.")
        module_name, attribute = provider.split(":", 1)
        try:
            schema = getattr(importlib.import_module(module_name), attribute)
        except (ImportError, AttributeError) as e:
            raise InternalServerError(f"Cannot load the '{name}' settings from '{provider}': {e}")
        if not isinstance(schema, AdminSettingsSchema):
            raise InternalServerError(f"'{provider}' is not an AdminSettingsSchema.")
        if schema.id != name:
            raise InternalServerError(f"The settings registered as '{name}' have the id '{schema.id}'.")
        return schema

    def _providers(self) -> dict[str, str]:
        try:
            with open(self._path) as fh:
                return _PROVIDERS.validate_python(yaml.safe_load(fh) or {})
        except FileNotFoundError:
            return {}
        except (OSError, yaml.YAMLError, ValidationError) as e:
            raise InternalServerError(f"Cannot read the Admin panel settings registry {self._path}: {e}")


def runner_module_name(load: str) -> str:
    """Return the module a job configuration ``load`` value refers to."""
    module_name = load.rsplit(":", 1)[0]
    if "." not in module_name:
        return f"{RUNNERS_PACKAGE}.{module_name}"
    return module_name


class AdminSettingsManager:
    """Builds and saves the settings forms shown in the Admin panel."""

    def __init__(
        self,
        extensions_manager: AdminExtensionsManager,
        registry: AdminSettingsRegistry,
        store: AdminSettingsStore,
        job_config: JobConfiguration,
    ) -> None:
        self._extensions_manager = extensions_manager
        self._registry = registry
        self._store = store
        self._job_config = job_config

    def get_form(self, extension_id: str, item_id: str) -> AdminSettingsForm:
        """Return the state of a settings item.

        An override that the schema no longer accepts is reported as no override.

        :raises ObjectNotFound: if there is no such settings item.
        :raises InternalServerError: if its schema or the saved overrides cannot be loaded.
        """
        schema = self._schema(extension_id, item_id)
        overrides = self._store.get_all(schema.id)
        settings = []
        for definition in schema.settings:
            override = overrides.get(definition.key)
            if override is not None and not schema.accepts(definition.key, override):
                override = None
            settings.append(
                AdminSettingState(
                    **definition.model_dump(),
                    configured_values=self._configured_values(schema, definition.key, definition.default),
                    override=override,
                )
            )
        return AdminSettingsForm(id=schema.id, title=schema.title, settings=settings)

    def update(self, extension_id: str, item_id: str, payload: AdminSettingsPayload) -> AdminSettingsForm:
        """Save overrides for a settings item and return its new state.

        :raises ObjectNotFound: if there is no such settings item.
        :raises RequestParameterInvalidException: if a key is not declared by the
            schema or a value is not one of its options. Nothing is saved then.
        :raises InternalServerError: if the schema cannot be loaded or the overrides
            cannot be saved.
        """
        schema = self._schema(extension_id, item_id)
        for key, value in payload.values.items():
            if schema.definition(key) is None:
                raise RequestParameterInvalidException(f"'{key}' is not a setting of '{schema.id}'.")
            if value is not None and not schema.accepts(key, value):
                raise RequestParameterInvalidException(f"'{value}' is not a valid value for '{key}'.")
        self._store.update(schema.id, payload.values)
        if payload.values:
            log.info("Admin panel settings of '%s' changed: %s", schema.id, payload.values)
        return self.get_form(extension_id, item_id)

    def _schema(self, extension_id: str, item_id: str) -> AdminSettingsSchema:
        for extension in self._extensions_manager.extensions:
            if extension.id != extension_id:
                continue
            for item in extension.items:
                if item.id == item_id and isinstance(item, AdminExtensionSettingsItem):
                    return self._registry.get(item.settings)
        raise ObjectNotFound(f"No settings item '{item_id}' in admin extension '{extension_id}'.")

    def _configured_values(
        self, schema: AdminSettingsSchema, key: str, default: str
    ) -> list[AdminSettingConfiguredValue] | None:
        if schema.runner_module is None:
            return None
        values = []
        for plugin in self._job_config.runner_plugins:
            if runner_module_name(plugin["load"]) != schema.runner_module:
                continue
            value = (plugin.get("kwds") or {}).get(key)
            values.append(
                AdminSettingConfiguredValue(
                    runner_id=plugin["id"], value=default if value in (None, "") else str(value)
                )
            )
        return values
