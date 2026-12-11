"""Index metadata used by cached tool APIs and search."""

import json
from collections.abc import (
    Iterable,
    Iterator,
)
from datetime import datetime
from typing import (
    Any,
)

from pydantic import (
    BaseModel,
    Field,
    model_validator,
    PrivateAttr,
)

from galaxy.tool_util.version import parse_version
from galaxy.tools import (
    DatabaseOperationTool,
    DataSourceTool,
    InteractiveTool,
    Tool,
    tool_types,
)
from galaxy.util.hash_util import md5_hash_str


class ToolIndexEntry(BaseModel):
    """Metadata needed for batch APIs and search without parsing a tool."""

    # === Identity ===
    id: str
    uuid: str | None = None
    version: str | None = None
    tool_shed_repository_id: str | None = None  # Link to repository

    # === Display ===
    name: str = ""
    description: str = ""
    # Capped help text for Whoosh; empty when unavailable.
    help_text: str = ""

    # === Classification ===
    icon: str | None = None
    xrefs: list[dict[str, Any]] = Field(default_factory=list)
    is_workflow_compatible: bool = True
    panel_section_id: str | None = None
    panel_section_name: str | None = None
    # True when declared in a tool-panel configuration.
    in_panel: bool = True
    labels: list[str] = Field(default_factory=list)
    edam_operations: list[str] = Field(default_factory=list)
    edam_topics: list[str] = Field(default_factory=list)

    # === Source Reference ===
    source_hash: str = ""
    source_class: str = "XmlToolSource"
    source_path: str | None = None
    # Source md5 for incremental population.
    file_hash: str | None = None

    # === Status ===
    hidden: bool = False
    disabled: bool = False
    require_login: bool = False

    # === Filter metadata ===
    # Tool subclass key used by filters and access checks.
    tool_type: str = "default"
    profile: float = 16.01
    # Stamped during converter discovery; type alone does not identify converters.
    is_datatype_converter: bool = False
    # User-facing ``<tool>`` config tags, distinct from labels.
    tags: list[str] = Field(default_factory=list)
    # Data-manager config id, which may differ from the XML tool id.
    data_manager_id: str | None = None

    # === Tests (for /api/tools/tests_summary) ===
    test_count: int = 0

    # === Requirements (for /api/tools/all_requirements, dependency endpoints) ===
    requirements: list[dict[str, Any]] = Field(default_factory=list)

    # === Container Info (for container resolution endpoints) ===
    container_requirements: list[dict[str, Any]] = Field(default_factory=list)
    produces_real_jobs: bool = True

    # === Tool Shed Info (for sanitize_allow, shed endpoints) ===
    tool_shed: str | None = None  # e.g., "toolshed.g2.bx.psu.edu"
    repository_name: str | None = None
    repository_owner: str | None = None
    changeset_revision: str | None = None
    is_local: bool = True  # True if not from tool shed

    # === Timestamps ===
    indexed_at: datetime | None = None

    # Derived from ``tool_type`` to avoid stale serialized values.

    @property
    def model_class(self) -> str:
        return self._tool_class.__name__

    @property
    def form_style(self) -> str:
        tool_class = self._tool_class
        regular = tool_class is Tool or issubclass(tool_class, (DatabaseOperationTool, InteractiveTool))
        return "regular" if regular else "special"

    @property
    def is_data_source(self) -> bool:
        return issubclass(self._tool_class, DataSourceTool)

    @property
    def _tool_class(self) -> type[Tool]:
        return tool_types.get(self.tool_type, Tool)


class ToolPanelItem(BaseModel):
    """A configuration-order panel placement, separate from deduplicated entries."""

    tool_id: str
    section_id: str | None = None
    section_name: str | None = None
    hidden: bool = False


class ToolIndex(BaseModel):
    """In-memory metadata index for batch tool APIs."""

    entries: dict[str, ToolIndexEntry] = Field(default_factory=dict)
    # Every indexed version; ``entries`` stores the default per id. Both maps
    # hold the same default entry object. Includes storage-only versions:
    # lookups that offer versions to users use :meth:`configured_versions`.
    entries_by_version: dict[str, dict[str, ToolIndexEntry]] = Field(default_factory=dict)
    by_section: dict[str, list[str]] = Field(default_factory=dict)
    # Configuration-order placements, including repeated tool ids.
    panel_items: list["ToolPanelItem"] = Field(default_factory=list)
    panel_views: dict[str, dict] = Field(default_factory=dict)
    built_at: datetime | None = None
    # Matching a fresh probe avoids a per-path coverage scan.
    freshness_token: str | None = None

    # Cached computations (not serialized)
    _requirements_cache: list[dict[str, Any]] | None = PrivateAttr(default=None)
    _tests_summary_cache: dict[str, dict[str, dict]] | None = PrivateAttr(default=None)
    _panel_item_by_key: dict[tuple[str, str | None], "ToolPanelItem"] | None = PrivateAttr(default=None)

    @model_validator(mode="after")
    def _share_default_entries_by_version(self) -> "ToolIndex":
        """Put the ``entries`` object in its version slot when that slot holds an equal copy."""
        for tool_id, default in self.entries.items():
            versions = self.entries_by_version.get(tool_id)
            if versions is None:
                continue
            version = default.version or ""
            if versions.get(version) == default:
                versions[version] = default
        self.select_configured_defaults()
        return self

    def iter_entries(self) -> Iterator[ToolIndexEntry]:
        """Every indexed entry, yielding a default shared with ``entries_by_version`` once.

        Also covers indexes serialized before ``entries_by_version`` existed.
        """
        seen: set[int] = set()
        for versions in self.entries_by_version.values():
            for entry in versions.values():
                seen.add(id(entry))
                yield entry
        for entry in self.entries.values():
            if id(entry) not in seen:
                yield entry

    def select_configured_defaults(self) -> None:
        """Replace storage-only defaults that shadow a configured version.

        Indexes persisted before :meth:`add_entry` preferred configured
        entries can hold an unconfigured bundled version as the default;
        repair them on load rather than invalidating published stores.
        """
        for tool_id, default in list(self.entries.items()):
            if default.in_panel:
                continue
            for entry in self.entries_by_version.get(tool_id, {}).values():
                if entry.in_panel and _preferred_default(entry, self.entries[tool_id]):
                    self.entries[tool_id] = entry

    def configured_versions(self, tool_id: str) -> dict[str, ToolIndexEntry]:
        """The versions of ``tool_id`` the toolbox offers.

        When a tool conf names some versions of an id, only those are
        offered, as the eager toolbox loads only them; storage-only versions
        (unconfigured bundled files) stay reachable by path. Ids with no
        configured version (converters, data managers) offer every version.
        """
        versions = self.entries_by_version.get(tool_id, {})
        configured = {version: entry for version, entry in versions.items() if entry.in_panel}
        return configured or versions

    def get_configured(self, tool_id: str, tool_version: str | None = None) -> ToolIndexEntry | None:
        """:meth:`get`, restricted to :meth:`configured_versions` for an explicit version."""
        if tool_version is None or tool_id not in self.entries_by_version:
            return self.get(tool_id, tool_version)
        return self.configured_versions(tool_id).get(tool_version)

    def invalidate_caches(self) -> None:
        """Invalidate all cached computations."""
        self._requirements_cache = None
        self._tests_summary_cache = None

    def get(self, tool_id: str, tool_version: str | None = None) -> ToolIndexEntry | None:
        """Get a tool entry by ID, optionally honoring a specific version.

        ``tool_version=None`` returns the default entry (see :meth:`add_entry`).
        ``tool_version`` provided returns the matching version's entry, or
        ``None`` if that exact version isn't indexed, storage-only ones
        included; toolbox lookups use :meth:`get_configured`.
        """
        if tool_version is not None:
            versions = self.entries_by_version.get(tool_id)
            if versions is None:
                # Backwards-compat for indexes serialized before
                # entries_by_version existed: fall through to default.
                entry = self.entries.get(tool_id)
                if entry and (entry.version or "") == tool_version:
                    return entry
                return None
            return versions.get(tool_version)
        return self.entries.get(tool_id)

    def add_entry(self, entry: ToolIndexEntry, *, new_placements_first: bool = False, supersede: bool = False) -> None:
        """Add an entry, populating both the default and per-version maps.

        The "default" entry per id (used by ``ToolIndex.get(tool_id)`` and
        the ``/api/tools`` listing) is the highest version per Galaxy's
        :func:`galaxy.tool_util.version.parse_version`. Pure
        string comparison fails on e.g. ``"0.1+galaxy6"`` vs ``"0.2"``
        (which compares as ``"0.1+..." < "0.2"`` lexically only by
        accident — a different prefix would flip the sign). A configured
        (``in_panel``) entry outranks every storage-only one, so a newer
        unconfigured bundled version never displaces the configured tool.

        ``new_placements_first``: place a not-yet-seen panel placement at
        the head of its section instead of the tail. Partial updates (a shed
        install adding a tool to an existing index) pass this to mirror the
        eager runtime behaviour, where ``update_or_append`` inserts the new
        tool at its conf-fragment position — the top of the section. Full
        rebuilds append, preserving conf order.

        ``supersede``: a storage-only shed entry, or a rescan of the slot's
        own file, replaces its id/version slot even when a configured entry
        holds it. Rescans and runtime writes pass this: a shed update indexes
        the new revision ad hoc before its conf entry catches up, and the old
        path may already be gone. A local storage-only twin at another path
        (a bundled copy) never displaces the configured entry.
        """
        self.invalidate_caches()
        version = entry.version or ""
        versions = self.entries_by_version.setdefault(entry.id, {})
        slot = versions.get(version)
        if slot is not None and not _preferred_default(entry, slot, replace_equal=True):
            # ``entry`` is storage-only and ``slot`` is configured.
            if not (supersede and (not entry.is_local or entry.source_path == slot.source_path)):
                return
        versions[version] = entry
        self._record_panel_item(entry, new_placements_first=new_placements_first)
        existing = self.entries.get(entry.id)
        if existing is not None and (existing.version or "") == version:
            self._select_default(entry.id)
        elif existing is None or _preferred_default(entry, existing, replace_equal=True):
            self.entries[entry.id] = entry

    def _select_default(self, tool_id: str) -> None:
        """Point ``entries[tool_id]`` at the preferred one of its versions."""
        remaining = iter(self.entries_by_version[tool_id].values())
        default = next(remaining)
        for candidate in remaining:
            if _preferred_default(candidate, default):
                default = candidate
        self.entries[tool_id] = default

    def remove_version(self, tool_id: str, version: str | None, keep_placements: bool = False) -> bool:
        """Remove one version of ``tool_id``, re-selecting its default.

        ``keep_placements`` keeps the id's panel placements, and their order,
        for a caller about to add the id again. Otherwise placements go with
        the last configured version, so a storage-only survivor stays out of
        the panel.
        """
        versions = self.entries_by_version.get(tool_id)
        if versions is None or (version or "") not in versions:
            return False
        versions.pop(version or "")
        if not versions:
            return self.remove_entry(tool_id, keep_placements=keep_placements)
        default = self.entries.get(tool_id)
        if default is None or (default.version or "") == (version or ""):
            self._select_default(tool_id)
        if not keep_placements and not any(entry.in_panel for entry in versions.values()):
            if self._drop_placements(tool_id):
                self.rebuild_panel_projections()
        self.invalidate_caches()
        return True

    def holds(self, entry: ToolIndexEntry) -> bool:
        """Whether the index already has ``entry`` and its placement, ignoring ``indexed_at``."""
        existing = self.entries_by_version.get(entry.id, {}).get(entry.version or "")
        if existing is None or existing.model_copy(update={"indexed_at": entry.indexed_at}) != entry:
            return False
        if not entry.in_panel:
            return True
        return any(
            (item.tool_id, item.section_id, item.section_name, item.hidden)
            == (entry.id, entry.panel_section_id, entry.panel_section_name, entry.hidden)
            for item in self.panel_items
        )

    def _record_panel_item(self, entry: ToolIndexEntry, new_placements_first: bool = False) -> None:
        """Record ``entry``'s panel placement, keyed on (tool id, section).

        Every ``add_entry`` call is one conf item, so appending here keeps
        placements in conf order; re-adding the same id in the same section
        (a rescan, a version bump) updates the existing placement in place.
        """
        if not entry.in_panel:
            return
        # Keyed lookup over ``panel_items`` — rebuilt lazily because private
        # attrs reset to their defaults on ``model_validate``.
        if self._panel_item_by_key is None or len(self._panel_item_by_key) != len(self.panel_items):
            self._panel_item_by_key = {(item.tool_id, item.section_id): item for item in self.panel_items}
        key = (entry.id, entry.panel_section_id)
        item = self._panel_item_by_key.get(key)
        if item is not None:
            item.section_name = entry.panel_section_name
            item.hidden = entry.hidden
            if entry.panel_section_id is not None:
                section_tool_ids = self.by_section.setdefault(entry.panel_section_id, [])
                if entry.id not in section_tool_ids:
                    section_tool_ids.append(entry.id)
            return
        item = ToolPanelItem(
            tool_id=entry.id,
            section_id=entry.panel_section_id,
            section_name=entry.panel_section_name,
            hidden=entry.hidden,
        )
        insert_at = len(self.panel_items)
        if new_placements_first:
            for position, existing in enumerate(self.panel_items):
                if existing.section_id == entry.panel_section_id:
                    insert_at = position
                    break
        self.panel_items.insert(insert_at, item)
        self._panel_item_by_key[key] = item
        if entry.panel_section_id is not None:
            section_tool_ids = self.by_section.setdefault(entry.panel_section_id, [])
            if entry.id not in section_tool_ids:
                if new_placements_first:
                    section_tool_ids.insert(0, entry.id)
                else:
                    section_tool_ids.append(entry.id)

    def rebuild_panel_projections(self) -> None:
        """Rebuild panel lookup state after replacing ``panel_items``."""
        self._panel_item_by_key = None
        by_section: dict[str, list[str]] = {}
        for item in self.panel_items:
            if item.section_id is None:
                continue
            section_tool_ids = by_section.setdefault(item.section_id, [])
            if item.tool_id not in section_tool_ids:
                section_tool_ids.append(item.tool_id)
        self.by_section = by_section

    def remove_entry(self, tool_id: str, keep_placements: bool = False) -> bool:
        """Remove a tool and every projection derived from it.

        ``keep_placements``: see :meth:`remove_version`.
        """
        removed = self.entries.pop(tool_id, None)
        removed_versions = self.entries_by_version.pop(tool_id, None)
        dropped = not keep_placements and self._drop_placements(tool_id)
        if removed is None and removed_versions is None and not dropped:
            return False
        self.rebuild_panel_projections()
        self.invalidate_caches()
        return True

    def _drop_placements(self, tool_id: str) -> bool:
        """Remove ``tool_id``'s panel placements; whether any were removed."""
        original_panel_size = len(self.panel_items)
        self.panel_items = [item for item in self.panel_items if item.tool_id != tool_id]
        return len(self.panel_items) != original_panel_size

    def list_all(
        self,
        section_id: str | None = None,
        include_hidden: bool = False,
    ) -> list[ToolIndexEntry]:
        """
        List tools with optional filtering.

        Args:
            section_id: Optional section ID to filter by.
            include_hidden: Whether to include hidden tools.

        Returns:
            List of matching tool entries.
        """
        if section_id:
            tool_ids = self.by_section.get(section_id, [])
            entries = [self.entries[tid] for tid in tool_ids if tid in self.entries]
        else:
            entries = list(self.entries.values())

        if not include_hidden:
            entries = [e for e in entries if not e.hidden]

        return entries

    def get_tests_summary(self) -> dict[str, dict[str, dict]]:
        """
        Return pre-computed tests summary from index.

        Returns:
            Dictionary of {tool_id: {version: {tool_name, count}}}.
        """
        if self._tests_summary_cache is not None:
            return self._tests_summary_cache

        summary: dict[str, dict[str, dict]] = {}
        for entry in self.entries.values():
            # Match the eager fallback in services.tools.ToolsService.get_tests_summary:
            # tools without tests, and datatype converters, are excluded entirely
            # (the eager loop skips ``tool.is_datatype_converter``).
            if not entry.test_count or entry.is_datatype_converter:
                continue
            if entry.id not in summary:
                summary[entry.id] = {}
            version_key = entry.version or "default"
            summary[entry.id][version_key] = {
                "tool_name": entry.name,
                "count": entry.test_count,
            }

        self._tests_summary_cache = summary
        return summary

    def get_all_requirements(self) -> list[dict[str, Any]]:
        """
        Return unique requirements from all tools.

        Returns:
            List of unique requirement dictionaries.
        """
        if self._requirements_cache is not None:
            return self._requirements_cache

        seen: set[tuple] = set()
        reqs: list[dict[str, Any]] = []

        for entry in self.entries.values():
            for req in entry.requirements:
                key = (req.get("name"), req.get("version"), req.get("type"))
                if key not in seen:
                    seen.add(key)
                    reqs.append(req)

        self._requirements_cache = reqs
        return reqs

    def get_panel_views(self) -> dict[str, dict]:
        """Return pre-computed panel view dictionaries."""
        return self.panel_views


def _preferred_default(entry: ToolIndexEntry, other: ToolIndexEntry, replace_equal: bool = False) -> bool:
    """Whether ``entry`` should be the default over ``other``: configured first, then newest."""
    if entry.in_panel != other.in_panel:
        return entry.in_panel
    new_v: Any
    old_v: Any
    try:
        new_v, old_v = parse_version(entry.version or "0"), parse_version(other.version or "0")
    except Exception:
        new_v, old_v = entry.version or "", other.version or ""
    return bool(new_v >= old_v if replace_equal else new_v > old_v)


# A persisted index (a store's index blob, a published bundle) is readable when it
# has this revision and every capability in ``INDEX_CAPABILITIES``.
#
# Bump the revision for a change that a Galaxy of the current revision would
# misread: a field removed, renamed or retyped, a new required field, or a
# changed meaning or projection ownership. A bump discards every persisted
# index, so Galaxy servers that load published bundles refuse to start until
# bundles built by this revision are published; never bump it on a release
# branch. test_index_schema.py fails on a model change that needs a bump.
INDEX_SCHEMA_REVISION = 1

# The data a persisted index holds. Add a capability when readers rely on data
# an index built by earlier code lacks: a new optional field, or an existing
# field the populator now fills differently (more or corrected values). A
# reader then rejects an index built without it (and the populator re-parses
# every tool, which an incremental build otherwise skips for unchanged tool
# files) instead of serving stale data, while an older Galaxy of the same
# revision keeps reading the index, ignoring a field it does not know.
INDEX_CAPABILITIES = (
    "tool-index.entries-by-version",
    "tool-index.help-text",
    "tool-index.panel-items",
    "tool-index.panel-views",
)

# md5 of the ToolIndex JSON schema and revision (the pattern
# tool_shed.managers.model_cache.hash_model uses — not imported from there,
# galaxy cannot depend on tool_shed). It changes with any model edit, field
# descriptions included, so it is stamped for diagnostics and for the Galaxy
# releases that matched indexes on it, and is not a compatibility check.
INDEX_SCHEMA_HASH = md5_hash_str(f"{INDEX_SCHEMA_REVISION}:{json.dumps(ToolIndex.model_json_schema())}")

# Capabilities of revision 1 indexes stamped only with INDEX_SCHEMA_HASH, by
# Galaxy releases that required an exact hash match. Their manifests list fewer
# capabilities and their index blobs none, and any other hash is a model that
# never shipped in a release or is no longer readable. The dev entries let a
# release_26.2 server read a bundle built by dev, ignoring its data inputs.
_SCHEMA_HASH_CAPABILITIES = {
    # release_26.2
    "c90ca5455dfe48a0179a2e1ea5ae7fe8": (
        "tool-index.entries-by-version",
        "tool-index.help-text",
        "tool-index.panel-items",
        "tool-index.panel-views",
    ),
    # dev, once ToolDataInput listed collection inputs (28109de0e19), and
    # after a description edit (957d4bdbf8a)
    "cd2d9b6a584d1ec7486abf805741b087": (
        "tool-index.data-inputs",
        "tool-index.entries-by-version",
        "tool-index.help-text",
        "tool-index.panel-items",
        "tool-index.panel-views",
    ),
    "eb1929cb8fb4afed1be9f7f5f927abae": (
        "tool-index.data-inputs",
        "tool-index.entries-by-version",
        "tool-index.help-text",
        "tool-index.panel-items",
        "tool-index.panel-views",
    ),
}


def index_stamp() -> dict[str, Any]:
    """The compatibility stamp written beside a persisted index."""
    return {
        "schema_revision": INDEX_SCHEMA_REVISION,
        "capabilities": sorted(INDEX_CAPABILITIES),
        "schema_hash": INDEX_SCHEMA_HASH,
    }


def missing_index_capabilities(capabilities: Iterable[str], schema_hash: str | None) -> list[str]:
    """The capabilities this Galaxy reads that an index with these stamps lacks."""
    provided = set(capabilities) | set(_SCHEMA_HASH_CAPABILITIES.get(schema_hash or "", ()))
    return sorted(set(INDEX_CAPABILITIES) - provided)


def index_stamp_errors(stamp: dict[str, Any]) -> list[str]:
    """Explain why this Galaxy cannot read an index persisted with ``stamp`` (see ``index_stamp``)."""
    schema_hash = stamp.get("schema_hash")
    revision = stamp.get("schema_revision")
    if revision is None and schema_hash in _SCHEMA_HASH_CAPABILITIES:
        revision = 1
    errors = []
    if revision != INDEX_SCHEMA_REVISION:
        errors.append(f"index schema revision {revision!r} != {INDEX_SCHEMA_REVISION}")
    if missing := missing_index_capabilities(stamp.get("capabilities") or (), schema_hash):
        errors.append(f"missing capabilities {missing!r}")
    return errors
