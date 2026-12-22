"""Models describing Admin panel extensions.

An admin extension is a directory containing a ``config.yml`` that declares a
section for the Admin panel and the items shown under it. Extensions are
declarative: they ship no JavaScript, and the client renders them from these
models alone.

A settings item shows a form for settings that a Galaxy component declares in
code as an ``AdminSettingsSchema``. The extension only names the schema.
"""

from collections import Counter
from typing import (
    Annotated,
    Any,
    Literal,
)

from pydantic import (
    ConfigDict,
    Discriminator,
    Field,
    model_validator,
    StringConstraints,
    Tag,
)

from galaxy.schema.schema import Model

IdentifierStr = Annotated[str, StringConstraints(pattern=r"^[A-Za-z][A-Za-z0-9_-]*$", max_length=64)]
# An absolute http(s) URL or a path from Galaxy's root; protocol-relative URLs are rejected.
UrlStr = Annotated[str, StringConstraints(pattern=r"^(https?://|/[^/]|/$)")]
# A Python object reference, "package.module:ATTRIBUTE".
ObjectReferenceStr = Annotated[
    str, StringConstraints(pattern=r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*:[A-Za-z_][A-Za-z0-9_]*$")
]


class AdminExtensionLinkItem(Model):
    """A panel entry that opens a URL, either framed inside Galaxy or in a new tab."""

    model_config = ConfigDict(extra="forbid")

    id: IdentifierStr = Field(..., description="Identifier of the item, unique within its extension.")
    type: Literal["link"] = Field("link", description="Item type.")
    title: str = Field(..., min_length=1, max_length=255, description="Text shown in the Admin panel.")
    url: UrlStr = Field(
        ..., description="URL to open: an absolute http(s) URL, or a path starting with '/' that is served by Galaxy."
    )
    target: Literal["iframe", "new_tab"] = Field(
        "iframe", description="Whether to show the URL inside the Galaxy center panel or open it in a new tab."
    )


class AdminExtensionSettingsItem(Model):
    """A panel entry that shows a form for settings declared by a Galaxy component."""

    model_config = ConfigDict(extra="forbid")

    id: IdentifierStr = Field(..., description="Identifier of the item, unique within its extension.")
    type: Literal["settings"] = Field(..., description="Item type.")
    title: str = Field(..., min_length=1, max_length=255, description="Text shown in the Admin panel.")
    settings: IdentifierStr = Field(
        ..., description="Name of the settings to show, as listed in the settings registry, such as 'gcp_batch'."
    )


def _item_type(value: Any) -> str:
    # An item without a type is a link.
    if isinstance(value, dict):
        return str(value.get("type", "link"))
    return str(getattr(value, "type", "link"))


AdminExtensionItem = Annotated[
    Annotated[AdminExtensionLinkItem, Tag("link")] | Annotated[AdminExtensionSettingsItem, Tag("settings")],
    Discriminator(_item_type),
]


class AdminExtension(Model):
    """One extension: a titled section of the Admin panel and its items."""

    model_config = ConfigDict(extra="forbid")

    id: IdentifierStr = Field(..., description="Identifier of the extension, unique across all loaded extensions.")
    section: str = Field(..., min_length=1, max_length=255, description="Section title shown in the Admin panel.")
    items: list[AdminExtensionItem] = Field(..., min_length=1, description="Items shown under the section.")

    @model_validator(mode="after")
    def check_unique_item_ids(self) -> "AdminExtension":
        counts = Counter(item.id for item in self.items)
        duplicates = sorted(item_id for item_id, count in counts.items() if count > 1)
        if duplicates:
            raise ValueError(f"Duplicate item ids in admin extension '{self.id}': {', '.join(duplicates)}")
        return self


class AdminSettingOption(Model):
    """One value an administrator can choose for a setting."""

    value: str = Field(..., description="The value stored and passed to the component.")
    label: str = Field(..., min_length=1, description="Text shown for the value.")


class AdminSettingDefinition(Model):
    """A setting an administrator can override from the Admin panel."""

    key: IdentifierStr = Field(..., description="Name of the setting, unique within its schema.")
    label: str = Field(..., min_length=1, description="Text shown next to the input.")
    help: str | None = Field(None, description="Longer explanation shown under the input.")
    options: list[AdminSettingOption] = Field(..., min_length=1, description="The values that can be chosen.")
    default: str = Field(..., description="The value used when neither the configuration nor an override sets one.")


class AdminSettingsSchema(Model):
    """The settings one Galaxy component lets an administrator override."""

    id: IdentifierStr = Field(..., description="Name the schema is registered under; overrides are stored under it.")
    title: str = Field(..., min_length=1, description="Heading shown above the form.")
    runner_module: str | None = Field(
        None,
        description="Module of the job runner that reads the settings, if a job runner does. The configured "
        "values are then taken from the job configuration's runner plugins loaded from this module.",
    )
    settings: list[AdminSettingDefinition] = Field(..., min_length=1, description="The settings.")

    def definition(self, key: str) -> AdminSettingDefinition | None:
        """Return the definition of ``key``, or None if the schema does not declare it."""
        return next((d for d in self.settings if d.key == key), None)

    def accepts(self, key: str, value: str) -> bool:
        """Whether ``value`` is one of the options declared for ``key``."""
        definition = self.definition(key)
        return definition is not None and any(option.value == value for option in definition.options)


class AdminSettingConfiguredValue(Model):
    """The value a runner plugin gets from the job configuration."""

    runner_id: str = Field(..., description="Id of the runner plugin in the job configuration.")
    value: str = Field(..., description="The configured value, or the default when the plugin sets none.")


class AdminSettingState(AdminSettingDefinition):
    """A setting with its configured values and the administrator's override, if any."""

    configured_values: list[AdminSettingConfiguredValue] | None = Field(
        ...,
        description="The value each matching runner plugin uses when there is no override, or null if the "
        "settings are not read by a job runner.",
    )
    override: str | None = Field(None, description="The value chosen in the Admin panel, or null if none.")


class AdminSettingsForm(Model):
    """The current state of a settings item."""

    id: IdentifierStr = Field(..., description="Identifier of the settings schema.")
    title: str = Field(..., description="Heading shown above the form.")
    settings: list[AdminSettingState] = Field(..., description="The settings and their current state.")


class AdminSettingsPayload(Model):
    """Overrides to save for a settings item."""

    values: dict[str, str | None] = Field(
        ...,
        description="New override per setting key. Null removes the override, so the configured value applies "
        "again. Settings that are not listed are left unchanged.",
    )
