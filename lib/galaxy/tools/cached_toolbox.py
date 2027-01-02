"""
CachedToolBox - on-demand tool loading with LRU caching.

This module provides a CachedToolBox that extends ToolBox but keeps only a
lightweight index in memory and loads full Tool objects on-demand with
LRU eviction.
"""

import logging
import os
import threading
from collections.abc import (
    Callable,
    Iterable,
    Iterator,
    Mapping,
)
from contextlib import contextmanager
from enum import StrEnum
from typing import (
    Any,
    cast,
    Literal,
    Optional,
    overload,
    TYPE_CHECKING,
    TypedDict,
)
from uuid import UUID

from cachetools import LRUCache

from galaxy.exceptions import (
    ConfigurationError,
    ObjectNotFound,
    RequestParameterInvalidException,
)
from galaxy.tool_util.deps.requirements import (
    ContainerDescription,
    ToolRequirements,
)
from galaxy.tool_util.ontologies.ontology_data import curated_tool_tags
from galaxy.tool_util.parser import get_tool_source
from galaxy.tool_util.patches import (
    patches_as_dicts,
    UnreadableToolPatchError,
)
from galaxy.tool_util.toolbox.base import (
    MaterializationReasonName,
    ToolConfRepository,
    ToolLike,
)
from galaxy.tool_util.toolbox.lineages.factory import CachedLineageMap
from galaxy.tool_util.toolbox.lineages.interface import ToolLineage
from galaxy.tool_util.version import parse_tool_version
from galaxy.tools.source_store import (
    StoredToolSource,
    ToolSourceStore,
)
from galaxy.tools.source_store.composite import CompositeToolSourceStore
from galaxy.tools.source_store.coordination import populate_once
from galaxy.tools.source_store.discover import discover_tools
from galaxy.tools.source_store.index import (
    ToolIndex,
    ToolIndexEntry,
    ToolPanelItem,
)
from galaxy.tools.source_store.populator import (
    conf_to_store_map,
    populate_for_paths,
    populate_store_inline,
)
from galaxy.tools.source_store.unavailable import UnavailableToolSourceStore
from galaxy.util.hash_util import md5_hash_file
from galaxy.util.path import StrPath
from galaxy.util.tool_version import (
    is_shed_guid,
    remove_version_from_guid,
    short_tool_id,
)
from . import (
    create_tool_from_source,
    DataManagerTool,
    tool_requires_galaxy_python_environment,
    tool_runner_link,
    ToolBox,
)

if TYPE_CHECKING:
    from galaxy.app import UniverseApplication
    from galaxy.managers.context import ProvidesUserContext
    from galaxy.model import User
    from galaxy.model.tool_shed_install import ToolShedRepository
    from galaxy.tools import Tool

log = logging.getLogger(__name__)


class MaterializationReason(StrEnum):
    DETAIL = "detail"
    DEPENDENCY = "dependency"
    EXECUTION = "execution"
    INSTALLATION = "installation"
    JOB_SETUP = "job_setup"
    PACKAGING = "packaging"
    SERIALIZATION = "serialization"
    TESTS = "tests"
    VALIDATION = "validation"


class ToolMaterializationError(RuntimeError):
    """A stored tool could not be promoted to a real ``Tool``."""

    def __init__(self, tool_id: str, message: str) -> None:
        super().__init__(f"Failed to materialize tool {tool_id!r}: {message}")
        self.tool_id = tool_id


MaterializeCallback = Callable[["ToolIndexEntry", MaterializationReason], "Tool"]


class CachedToolOverrides(TypedDict, total=False):
    """Metadata mutations made by the eager toolbox registration pipeline."""

    name: str
    version: str | None
    hidden: bool
    labels: list[str]
    tool_shed: str | None
    repository_name: str | None
    repository_owner: str | None
    installed_changeset_revision: str | None
    guid: str | None
    old_id: str
    tool_tags: list[str]
    tool_shed_repository: "ToolShedRepository | None"
    tool_errors: str | None


class CachedTool:
    """Lightweight stand-in for ``galaxy.tools.Tool`` backed by a ``ToolIndexEntry``.

    It forwards indexed attributes and reapplies pipeline mutations after
    materialisation. Unknown attributes raise so accidental eager paths are
    found and classified explicitly.
    """

    __slots__ = (
        "_containers",
        "_entry",
        "_is_admin_user",
        "_lineage",
        "_materialize_cb",
        "_overrides",
        "_preserve_python_environment",
        "_requirements",
        "_url_prefix",
        "dependencies",
    )

    # Cached sources are content-addressed, so file watching is a no-op.
    _macro_paths: tuple = ()

    # --- forwarded entry surface ---
    @property
    def id(self) -> str:
        return self._entry.id

    @property
    def uuid(self) -> str | None:
        return self._entry.uuid

    @property
    def name(self) -> str:
        return self._overrides.get("name", self._entry.name)

    @name.setter
    def name(self, value: str) -> None:
        self._overrides["name"] = value

    @property
    def description(self) -> str:
        return self._entry.description

    @property
    def tool_type(self) -> str:
        return self._entry.tool_type

    @property
    def tags(self) -> list[str]:
        return self._entry.tags

    @property
    def require_login(self) -> bool:
        return self._entry.require_login

    @property
    def edam_operations(self) -> list[str]:
        return self._entry.edam_operations

    @property
    def edam_topics(self) -> list[str]:
        return self._entry.edam_topics

    @property
    def icon(self) -> str | None:
        return self._entry.icon

    @property
    def xrefs(self) -> list[dict[str, Any]]:
        return self._entry.xrefs

    @property
    def is_workflow_compatible(self) -> bool:
        return self._entry.is_workflow_compatible

    @property
    def is_datatype_converter(self) -> bool:
        return self._entry.is_datatype_converter

    # Eager ``_load_tool_tag_set`` (base.py:964-987) mutates these post-create.
    @property
    def version(self) -> str | None:
        return self._overrides.get("version", self._entry.version)

    @version.setter
    def version(self, value: str | None) -> None:
        self._overrides["version"] = value

    @property
    def hidden(self) -> bool:
        return self._overrides.get("hidden", self._entry.hidden)

    @hidden.setter
    def hidden(self, value: bool) -> None:
        self._overrides["hidden"] = value

    @property
    def labels(self) -> list[str]:
        return self._overrides.get("labels", self._entry.labels)

    @labels.setter
    def labels(self, value: list[str]) -> None:
        self._overrides["labels"] = value

    @property
    def tool_shed(self) -> str | None:
        return self._overrides.get("tool_shed", self._entry.tool_shed)

    @tool_shed.setter
    def tool_shed(self, value: str | None) -> None:
        self._overrides["tool_shed"] = value

    @property
    def repository_name(self) -> str | None:
        return self._overrides.get("repository_name", self._entry.repository_name)

    @repository_name.setter
    def repository_name(self, value: str | None) -> None:
        self._overrides["repository_name"] = value

    @property
    def repository_owner(self) -> str | None:
        return self._overrides.get("repository_owner", self._entry.repository_owner)

    @repository_owner.setter
    def repository_owner(self, value: str | None) -> None:
        self._overrides["repository_owner"] = value

    @property
    def installed_changeset_revision(self) -> str | None:
        return self._overrides.get("installed_changeset_revision", self._entry.changeset_revision)

    @installed_changeset_revision.setter
    def installed_changeset_revision(self, value: str | None) -> None:
        self._overrides["installed_changeset_revision"] = value

    def __init__(
        self,
        entry: "ToolIndexEntry",
        materialize_callback: MaterializeCallback,
        is_admin_user: Callable[["User"], bool],
        *,
        preserve_python_environment: str = "legacy_only",
        url_prefix: str = "/",
    ) -> None:
        self._entry = entry
        self._materialize_cb = materialize_callback
        self._is_admin_user = is_admin_user
        self._preserve_python_environment = preserve_python_environment
        self._url_prefix = url_prefix
        self._overrides: CachedToolOverrides = {}
        self._requirements: ToolRequirements | None = None
        self._containers: list[ContainerDescription] | None = None
        # Assigned by AbstractToolBox.__add_tool via _lineage_map.register(tool).
        self._lineage: ToolLineage | None = None
        # ``DependencyManager.requirements_to_dependencies`` caches resolved
        # dependencies on the tool instance it was handed (the admin
        # dependency summary passes stubs); mirror ``Tool.__init__``'s default.
        self.dependencies: list = []

    def replace_entry(self, entry: "ToolIndexEntry") -> None:
        self._entry = entry
        self._requirements = None
        self._containers = None

    # --- derived properties ---
    @property
    def guid(self) -> str | None:
        return self._overrides.get("guid") or (self._entry.id if is_shed_guid(self._entry.id) else None)

    @guid.setter
    def guid(self, value: str | None) -> None:
        self._overrides["guid"] = value

    @property
    def old_id(self) -> str:
        if "old_id" in self._overrides:
            return self._overrides["old_id"]
        return short_tool_id(self._entry.id)

    @old_id.setter
    def old_id(self, value: str) -> None:
        self._overrides["old_id"] = value

    @property
    def tool_tags(self) -> list[str]:
        # Mirror ``Tool.__init__``'s ``all_ids`` construction: the curated
        # tag mapping is keyed purely by tool id, so the stub can answer
        # ``AbstractToolBox.curated_tool_tags``'s full-toolbox sweep without
        # materialising anything.
        if "tool_tags" in self._overrides:
            return self._overrides["tool_tags"]
        tool_id = (self._entry.id or "").lower()
        if not tool_id:
            return []
        all_ids = [tool_id]
        old_id = self.old_id.lower()
        if old_id and old_id != tool_id:
            all_ids = [tool_id, tool_id.rsplit("/", 1)[0], old_id]
        return curated_tool_tags(all_ids)

    @tool_tags.setter
    def tool_tags(self, value: list[str]) -> None:
        self._overrides["tool_tags"] = value

    @property
    def config_file(self) -> str | None:
        return self._entry.source_path

    @property
    def lineage(self) -> ToolLineage | None:
        return self._lineage

    def get_panel_section(self) -> tuple[str, str] | tuple[None, None]:
        """Answer the tool's ``(section_id, section_name)`` off the entry.

        ``Tool.get_panel_section`` resolves this through
        ``toolbox.get_section_for_tool`` (a panel lookup), but the populator
        already stamps the placement onto ``ToolIndexEntry``. Full-toolbox
        sweeps read this — e.g. ``AgentTools.get_tool_categories`` iterates
        ``toolbox.tools()`` and reads ``get_panel_section()[1]`` per tool —
        so forwarding off the entry keeps that O(N) walk from materialising
        every tool.
        """
        entry = self._entry
        if entry.panel_section_id:
            return (entry.panel_section_id, entry.panel_section_name or "")
        return (None, None)

    @property
    def version_object(self):
        return parse_tool_version(self._entry.version or "")

    @property
    def tool_shed_repository(self) -> "ToolShedRepository | None":
        # The eager pipeline sets this on the real ``Tool`` for shed-installed
        # tools (passing ``tool_shed_repository=<repo>`` to ``create_tool``);
        # the CachedTool stub doesn't carry the repo object. Default to None —
        # callers that need a real ``ToolShedRepository`` go through
        # materialisation via ``_materialize_for_cached_tool``, which routes the
        # repo lookup via ``_lookup_tool_shed_repository``.
        return self._overrides.get("tool_shed_repository")

    @tool_shed_repository.setter
    def tool_shed_repository(self, value: "ToolShedRepository | None") -> None:
        self._overrides["tool_shed_repository"] = value

    @property
    def tool_errors(self) -> str | None:
        return self._overrides.get("tool_errors")

    @tool_errors.setter
    def tool_errors(self, value: str | None) -> None:
        self._overrides["tool_errors"] = value

    @property
    def requirements(self) -> ToolRequirements:
        if self._requirements is None:
            self._requirements = ToolRequirements.from_list(cast(Any, self._entry.requirements))
        return self._requirements

    @property
    def tool_requirements(self) -> ToolRequirements:
        return self.requirements.packages

    @property
    def containers(self) -> list[ContainerDescription]:
        if self._containers is None:
            self._containers = [
                ContainerDescription.from_dict(container) for container in self._entry.container_requirements
            ]
        return self._containers

    @property
    def installed_tool_dependencies(self):
        # Standalone population has no install-database session. This matches
        # the ToolConfRepository used when a cached shed tool materializes.
        return None

    @property
    def produces_real_jobs(self) -> bool:
        return self._entry.produces_real_jobs

    @property
    def requires_galaxy_python_environment(self) -> bool:
        return tool_requires_galaxy_python_environment(
            tool_type=self.tool_type,
            profile=self._entry.profile,
            preserve_python_environment=self._preserve_python_environment,
            tool_shed=self.tool_shed,
            old_id=self.old_id,
            version=self.version,
        )

    # --- entry-only methods (no materialise) ---
    def allow_user_access(self, user: "User | None", attempting_access: bool = True) -> bool:
        """Mirror of :meth:`Tool.allow_user_access` derived from index metadata.

        ``DataManagerTool`` overrides ``allow_user_access`` to require admin
        (lib/galaxy/tools/__init__.py:3893). On the stub we can't dispatch
        polymorphically on subclass, so branch on ``tool_type`` instead.
        Dynamic tools are materialized before unprivileged access checks.
        """
        if self.require_login and user is None:
            return False
        if self.tool_type == DataManagerTool.tool_type:
            if user is None or not bool(self._is_admin_user(user)):
                if attempting_access:
                    user_id = None
                    if user is not None:
                        user_id = user.id
                    log.debug(
                        "User (%s) attempted to access a data manager tool (%s), but is not an admin.",
                        user_id,
                        self.id,
                    )
                return False
        return True

    def to_panel_entry(self, trans: "ProvidesUserContext | None" = None) -> dict[str, Any]:
        """Cheap entry-shape dict for the panel-view walk.

        Returned by :meth:`AbstractToolBox.get_tool_to_dict` when no help
        payload was requested. Stays off the materialise path entirely so
        ``/api/tool_panels/{view}`` and ``/api/tools?in_panel=true`` don't
        parse every tool on the first request.
        """
        entry = self._entry
        if self._lineage is not None:
            versions = list(self._lineage.tool_versions)
        else:
            versions = [entry.version] if entry.version else []
        link = tool_runner_link(self._url_prefix, self.id, entry.is_data_source)
        payload: dict[str, Any] = {
            "model_class": entry.model_class,
            "id": self.id,
            "name": self.name,
            "version": self.version,
            "description": self.description,
            "labels": self.labels if self.labels else [],
            "icon": entry.icon,
            "edam_operations": entry.edam_operations or [],
            "edam_topics": entry.edam_topics or [],
            "hidden": self.hidden,
            "is_workflow_compatible": entry.is_workflow_compatible,
            "xrefs": entry.xrefs or [],
            "versions": versions,
            "hidden_versions": [],
            "link": link,
            "panel_section_id": entry.panel_section_id,
            "panel_section_name": entry.panel_section_name,
            "form_style": entry.form_style,
        }
        if entry.uuid:
            payload["uuid"] = entry.uuid
        if entry.tool_shed:
            payload["tool_shed_repository"] = {
                "name": entry.repository_name,
                "owner": entry.repository_owner,
                "changeset_revision": entry.changeset_revision,
                "tool_shed": entry.tool_shed,
            }
        if trans is not None and trans.user_is_admin:
            payload["config_file"] = entry.source_path
            if (patches := patches_as_dicts(entry.patch)) is not None:
                payload["patches"] = patches
        return payload

    def to_dict(self, trans=None, link_details: bool = False, tool_help: bool = False, **kw) -> dict[str, Any]:
        """Delegate detail serialization, falling back if the stored source cannot load."""
        try:
            materialized = self.materialize(MaterializationReason.DETAIL)
        except ToolMaterializationError:
            log.exception("CachedTool.to_dict could not materialize %s; falling back to indexed metadata", self.id)
            return self.to_panel_entry(trans)
        return materialized.to_dict(trans, link_details=link_details, tool_help=tool_help, **kw)

    # --- materialisation ---
    def materialize(self, reason: MaterializationReason) -> "Tool":
        real = self._materialize_cb(self._entry, reason)
        try:
            for name, value in self._overrides.items():
                setattr(real, name, value)
            if self.hidden:
                real.hidden = True
            if self._lineage is not None:
                real._lineage = self._lineage
        except Exception as exc:
            raise ToolMaterializationError(self.id, "could not apply cached metadata") from exc
        return real


# File mtimes come from a coarse clock that can trail indexed_at, so files stamped this close are hashed anyway.
MTIME_SLACK_SECONDS = 2


def edited_tool_files(stores: Iterable[ToolSourceStore]) -> dict[str, str | None]:
    """Tool files of writable ``stores`` edited since indexed, mapped to their shed guid (or ``None``).

    Like the eager ToolCache, only files modified since indexing are hashed,
    against the hash recorded on their entry. Changes made only in an
    imported macro file leave the tool file's hash unchanged and are missed.
    """
    changed: dict[str, str | None] = {}
    checked: set[str] = set()
    for store in stores:
        if store.read_only:
            continue
        index = store.load_index()
        if index is None:
            continue
        for entry in index.iter_entries():
            path = entry.source_path
            if not path or not entry.file_hash or path in checked:
                continue
            checked.add(path)
            try:
                mtime = os.stat(path).st_mtime
            except OSError:
                continue
            if entry.indexed_at is not None and mtime < entry.indexed_at.timestamp() - MTIME_SLACK_SECONDS:
                continue
            file_hash = md5_hash_file(path)
            if file_hash is not None and file_hash != entry.file_hash:
                changed[path] = entry.id if is_shed_guid(entry.id) else None
    return changed


class CachedToolBox(ToolBox):
    """
    ToolBox that loads tools on-demand from the tool source store.

    Extends ToolBox but overrides initialization to avoid loading all tools
    at startup. Keeps a lightweight index in memory for API responses,
    but only loads full Tool objects when needed for execution or form building.
    """

    def __init__(
        self,
        config_filenames: list[str],
        tool_root_dir: str,
        app: "UniverseApplication",
        tool_source_store: ToolSourceStore | None,
        cache_size: int = 500,
        save_integrated_tool_panel: bool = True,
        reindex_edited_sources: bool = False,
    ) -> None:
        # Needed by the overridden initialization invoked from ``super()``.
        self._store = tool_source_store
        self._reindex_edited_sources = reindex_edited_sources
        self._tool_object_cache: LRUCache[tuple[str, str, str], Tool] = LRUCache(maxsize=cache_size)
        self._cache_lock = threading.RLock()
        self._materialization_locks = tuple(threading.Lock() for _ in range(64))
        self._cached_tools: dict[tuple[str, str], CachedTool] = {}
        # Batch endpoints must not increment this test-visible counter.
        self._cached_materialize_count = 0
        self._tool_index: ToolIndex | None = None
        # Rebuilt after the eager walk for shed short-id lookups.
        self._shed_short_id_to_guids: dict[str, set[str]] = {}
        self._index_source_paths_cache: tuple[ToolIndex, set[str]] | None = None
        self._guid_sibling_versions_cache: tuple[ToolIndex, int, dict[str, list[tuple[str, str]]]] | None = None
        self._indexed_panel_positioned_keys: set[str] | None = None
        # Entries stamped inside ``batch_index_writes``, persisted when it exits.
        self._deferred_index_entries: dict[tuple[str, str], ToolIndexEntry] | None = None

        super().__init__(
            config_filenames=config_filenames,
            tool_root_dir=tool_root_dir,
            app=app,
            save_integrated_tool_panel=save_integrated_tool_panel,
        )

        self._rebuild_shed_short_id_map()

        log.info(
            "CachedToolBox initialized with %d tools (cache_size=%d, parsed=%d, from_store=%d)",
            len(self._tools_by_id),
            cache_size,
            self._tools_parsed_from_file,
            self._tools_loaded_from_store,
        )

    def _init_tools_from_configs(self, config_filenames: list[str]) -> None:
        """Load or populate the index, then let the eager walk register stubs."""
        # Index-backed lineages reflect reloads and all known versions.
        self._lineage_map = CachedLineageMap(self, versions_for=self._index_versions_for)
        self._tool_panel_loaded_from_index = False
        if self._store is not None:
            self._require_read_only_store_indexes()
            self._log_read_only_tool_patches()
            self._tool_index = self._store.load_index() or ToolIndex()
            if self._index_needs_population():
                self._populate_once(self._index_needs_population)
            elif self._reindex_edited_sources:
                self._reindex_edited_tool_files()
            self._warn_exposed_tools()
        else:
            self._tool_index = ToolIndex()
        if self._init_tools_from_index(config_filenames):
            return
        super()._init_tools_from_configs(config_filenames)

    def _require_read_only_store_indexes(self) -> None:
        """Refuse to build when a read-only store cannot supply its index.

        Nothing local can populate a read-only store, so its conf's tools
        would either be parsed and kept resident (eager-toolbox memory in a
        deployment sized for cached mode) or self-heal one populate and one
        whole-index write at a time. Fail instead: at boot Galaxy does not
        start, and a toolbox reload keeps the current toolbox.
        """
        if not isinstance(self._store, CompositeToolSourceStore):
            return
        unavailable = self._store.unavailable_read_only_member_names
        if not unavailable:
            return
        reasons = []
        for name, member in self._store.members:
            if name not in unavailable:
                continue
            if isinstance(member, UnavailableToolSourceStore):
                reasons.append(member.reason)
            else:
                reasons.append(f"read-only tool source store {name!r} has no loadable index")
        raise ConfigurationError(
            "Cannot load the cached toolbox: "
            + "; ".join(reasons)
            + ". Publish a tool source bundle built with this Galaxy version's populate_store.py,"
            " or remove the store from tool_source_stores and from its tool conf."
        )

    def _log_read_only_tool_patches(self) -> None:
        """Log each read-only member's build-time tool patches; local tool_patch_paths never override them."""
        local = self.app.tool_patches.collections_summary() if self.app.tool_patches else None
        for name, member in self._member_stores():
            if not member.read_only or isinstance(member, UnavailableToolSourceStore):
                continue
            index = member.load_index()
            published = index.tool_patch_collections if index else None
            log.info("Read-only tool source store %s was built with tool patches: %s", name, published)
            if published != local:
                log.info("Read-only tool source store %s keeps its own tool patches, not the local configuration", name)

    def _warn_exposed_tools(self) -> None:
        """Warn about each stored tool whose recorded patch states are ``exposed``.

        Stored tools aren't patched again in this process, so the tool patch database's warning, once per tool
        and exposure in the process, is logged from their index entries.
        """
        if self.app.tool_patches is None or self._tool_index is None:
            return
        for entry in self._tool_index.entries.values():
            if entry.patch is not None:
                self.app.tool_patches.warn_exposed(entry.patch)

    def _member_stores(self) -> list[tuple[str, ToolSourceStore]]:
        if self._store is None:
            return []
        if isinstance(self._store, CompositeToolSourceStore):
            return self._store.members
        return [("__default__", self._store)]

    def _reindex_edited_tool_files(self) -> None:
        """Re-index writable-store tool files edited in place since they were indexed.

        The freshness token covers conf contents, not tool files, so a
        toolbox reload after editing a local tool's XML would otherwise keep
        serving the indexed definition.
        """
        try:
            changed = edited_tool_files(store for _name, store in self._member_stores())
            if not changed:
                return
            log.info("CachedToolBox: re-indexing %d tool file(s) changed since they were indexed", len(changed))
            # Reloads the index when it was written, by this populate or by a
            # peer process reloading at the same time.
            self.index_tool_files(changed)
        except Exception as e:
            log.warning("Re-indexing edited tool files raised; serving the indexed definitions: %s", e)

    def _init_tools_from_index(self, config_filenames: list[str]) -> bool:
        """Register stubs directly from a fresh index.

        The generic toolbox walk still parses every tool-conf item and routes
        each tool through ``load_item``. In cached-toolbox mode, a populated source-store
        index already carries the panel placements (``ToolIndex.panel_items``)
        the walk would produce, so replay those instead. If the index predates
        placement recording, return ``False`` and let the parent
        implementation take the conservative path.
        """
        placements = self._index_panel_items()
        if not placements:
            return False
        # ``_index_panel_items`` only returns placements when the index is
        # populated, so it is non-None here.
        assert self._tool_index is not None
        if missing := self._panel_ids_missing_from_index(placements):
            log.info(
                "CachedToolBox fast panel init found %d panel ids missing from index; running populator",
                len(missing),
            )
            self._populate_once(lambda: bool(self._panel_ids_missing_from_index()))
            placements = self._index_panel_items()
            missing = self._panel_ids_missing_from_index(placements)
            if missing or not placements:
                log.debug("CachedToolBox fast panel init disabled; %d panel ids still missing from index", len(missing))
                return False
        assert self._tool_index is not None
        positioned_panel_keys = set(self._integrated_tool_panel)
        stubs_by_id: dict[str, CachedTool] = {}
        for entry in self._tool_index.entries.values():
            stubs_by_id[entry.id] = self._register_cached_entry(entry, place_in_panel=False)
        placed = 0
        for placement in placements:
            stub = stubs_by_id.get(placement.tool_id)
            if stub is None:
                continue
            self._place_stub_in_integrated_panel(stub, placement.section_id, placement.section_name)
            placed += 1
        self._load_indexed_panel_structure(config_filenames, positioned_panel_keys)
        super()._load_tool_panel()
        log.debug(
            "CachedToolBox registered %d indexed tools (%d panel placements) without loading tool definitions",
            len(stubs_by_id),
            placed,
        )
        self._tool_panel_loaded_from_index = True
        return True

    def _panel_ids_missing_from_index(self, placements: list[ToolPanelItem] | None = None) -> set[str]:
        assert self._tool_index is not None
        if placements is None:
            placements = self._index_panel_items()
        return {p.tool_id for p in placements if p.tool_id not in self._tool_index.entries}

    def _load_indexed_panel_structure(
        self,
        config_filenames: list[str],
        positioned_panel_keys: set[str],
    ) -> None:
        """Replay panel configuration through the eager traversal without loading tools."""
        self._indexed_panel_positioned_keys = positioned_panel_keys
        try:
            super()._init_tools_from_configs(config_filenames)
        finally:
            self._indexed_panel_positioned_keys = None

    def _load_tools_from_tool_config(self) -> bool:
        return self._indexed_panel_positioned_keys is None

    def _load_tool_config_into_live_panel(self) -> bool:
        if self._indexed_panel_positioned_keys is not None:
            return False
        return super()._load_tool_config_into_live_panel()

    def _integrated_panel_section_is_positioned(self, key: str) -> bool:
        if self._indexed_panel_positioned_keys is not None:
            return key in self._indexed_panel_positioned_keys
        return super()._integrated_panel_section_is_positioned(key)

    def _mark_integrated_panel_section_positioned(self, key: str) -> None:
        if self._indexed_panel_positioned_keys is not None:
            self._indexed_panel_positioned_keys.add(key)
        else:
            super()._mark_integrated_panel_section_positioned(key)

    def _load_tool_panel(self) -> None:
        if self._tool_panel_loaded_from_index:
            return
        super()._load_tool_panel()

    def _index_panel_items(self) -> list[ToolPanelItem]:
        """The index's conf-ordered panel placements, latest version only.

        Placements of non-newest versions of a lineage are dropped the same
        way the old id-based fast path collapsed them — the panel shows the
        latest version, older ones stay reachable through the lineage.
        """
        if self._tool_index is None:
            return []
        placements = self._tool_index.panel_items
        if not placements:
            return []
        ordered_ids: list[str] = []
        seen: set[str] = set()
        for placement in placements:
            if placement.tool_id in seen:
                continue
            seen.add(placement.tool_id)
            ordered_ids.append(placement.tool_id)
        keep = set(self._latest_panel_tool_ids(ordered_ids))
        return [placement for placement in placements if placement.tool_id in keep]

    def _latest_panel_tool_ids(self, tool_ids: list[str]) -> list[str]:
        """Collapse each lineage's placements to its newest version's id.

        Hidden and visible entries collapse independently (the lineage key
        carries ``entry.hidden``): :meth:`_place_stub` mirrors every
        placement into the integrated panel — hidden included — but only
        visible ones into the live panel. Dropping hidden entries here (as an
        earlier revision did) kept their placements from ever reaching
        ``_place_stub``, so a fast-path boot persisted
        ``integrated_tool_panel.xml`` without hidden tools, losing their
        positions. Keeping the latest hidden lineage member routes its
        placement to the integrated projection while a visible sibling in the
        same lineage still reaches the live panel.
        """
        if self._tool_index is None:
            return tool_ids
        ordered_lineages: list[tuple[str | None, str, bool]] = []
        latest_by_lineage: dict[tuple[str | None, str, bool], ToolIndexEntry] = {}
        for tool_id in tool_ids:
            entry = self._tool_index.entries.get(tool_id)
            if entry is None:
                continue
            lineage_id = remove_version_from_guid(entry.id) or entry.id
            lineage_key = (entry.panel_section_id, lineage_id, entry.hidden)
            current = latest_by_lineage.get(lineage_key)
            if current is None:
                ordered_lineages.append(lineage_key)
                latest_by_lineage[lineage_key] = entry
            elif self._index_entry_newer(entry, current):
                latest_by_lineage[lineage_key] = entry
        return [latest_by_lineage[lineage_key].id for lineage_key in ordered_lineages]

    def _index_entry_newer(self, entry: ToolIndexEntry, other: ToolIndexEntry) -> bool:
        try:
            return parse_tool_version(entry.version or "0") > parse_tool_version(other.version or "0")
        except Exception:
            return (entry.version or "") > (other.version or "")

    def _index_needs_population(self) -> bool:
        """Return True when at least one config-discovered tool path is absent
        from the store.

        The stored paths are fetched as one bulk set up front
        (``list_source_paths``) so the conf walk costs a set lookup per tool
        instead of a store query per tool — on a CVMFS-scale deployment the
        per-tool round trips dominated boot time.

        Confs routed to read-only stores are not walked at all: their
        coverage is the trust/schema gate's job (``index_is_fresh``). Tools
        such a conf lists that its store lacks (shed installs since it was
        published) reach the default store through the install's partial
        populate, or through the full populate a conf change triggers; one
        that slips past both falls through to the eager parse in
        ``create_tool``.
        """
        if self._store is None:
            return False
        if not self._tool_index or not self._tool_index.entries:
            return True
        # Freshness fast path: read-only members are trusted whenever their
        # index loads (published together with their tools — the CVMFS
        # model); writable members compare their probe against the token
        # the populator stamped. When every member reports fresh, the store
        # provably covers the current tree — skip the conf walk (and its
        # per-file existence stats) entirely. See
        # ``galaxy.tools.source_store.freshness``.
        fresh = self._store.index_is_fresh()
        if fresh is True:
            if self._writable_store_index_needs_population():
                return True
            log.info("Tool source store index is fresh; skipping index coverage scan")
            return False
        if fresh is False:
            log.info("Tool source store index is stale; running populator")
            return True
        try:
            stored_paths = self._store.list_source_paths()
            only_confs = None
            if isinstance(self._store, CompositeToolSourceStore):
                read_only_stores = self._store.read_only_member_names
                if read_only_stores:
                    conf_to_store = conf_to_store_map(self.app.config)
                    only_confs = {c for c, name in conf_to_store.items() if name not in read_only_stores}
            for d in discover_tools(self.app.config, only_confs=only_confs):
                if d.path not in stored_paths:
                    return True
        except Exception as e:
            log.warning("Index coverage check raised; running populator defensively: %s", e)
            return True
        return False

    def _writable_store_index_needs_population(self) -> bool:
        """Return True when an index entry references a source the store lost.

        The invariant that matters is one-directional: every ``source_hash``
        the index references must resolve to a stored row, or materialising
        that tool would fail. The reverse is not staleness — the store is
        append-only (only ``reconcile_index`` prunes), so rows orphaned by a
        content change, an ad-hoc self-heal superseded by conf context, or an
        uninstall accumulate legitimately. A symmetric comparison here turned
        one such orphan into a full inline repopulate on every boot and
        reload, permanently defeating the freshness-token scan skip.
        """
        for store_name, store in self._member_stores():
            if store.read_only:
                continue
            source_hashes = set(store.list_all())
            index = store.load_index()
            index_hashes: set[str] = set()
            if index is not None:
                index_hashes.update(entry.source_hash for entry in index.iter_entries() if entry.source_hash)
            dangling = index_hashes - source_hashes
            if dangling:
                log.info(
                    "Tool source store index for %s references %d source(s) missing from the store "
                    "(%d indexed, %d stored); running populator",
                    store_name,
                    len(dangling),
                    len(index_hashes),
                    len(source_hashes),
                )
                return True
            orphaned = len(source_hashes - index_hashes)
            if orphaned:
                log.debug(
                    "Tool source store %s holds %d source row(s) no index entry references "
                    "(superseded content or ad-hoc rows; reconcile_index prunes them)",
                    store_name,
                    orphaned,
                )
        return False

    def _populate_once(self, still_needed: Callable[[], bool]) -> None:
        """Populate inline unless another process sharing the store does it first.

        Every process booting or reloading against a stale store would
        otherwise populate it at the same time; the others wait for the one
        holding the store's populate lease and then load its index.
        ``still_needed`` runs on the reloaded index under the lease unless a
        peer's populate is used.
        """

        def reload_and_check() -> bool:
            self._reload_tool_index()
            return still_needed()

        def populate() -> None:
            self._run_inline_populator()
            # The inline populator writes through a separate store instance.
            self._reload_tool_index()

        def peer_result_usable() -> bool:
            self._reload_tool_index()
            # An index this Galaxy cannot load (e.g. written by another
            # version during a rolling upgrade) reloads as empty.
            return bool(self._tool_index and self._tool_index.entries)

        lease = self._store.populate_lease() if self._store is not None else None
        populate_once(lease, reload_and_check, populate, peer_result_usable=peer_result_usable)

    def _reload_tool_index(self) -> None:
        if self._store is not None:
            self._store.invalidate_index_cache()
            self._tool_index = self._store.load_index() or ToolIndex()

    def _run_inline_populator(self) -> None:
        """Cold-start hook: write source rows and metadata in this process.

        Wraps ``populator.populate_store_inline`` so boot can use the same
        single-writer machinery as the CLI script and the shed-install
        reroute. Failures here surface to the operator: the eager walk that
        follows calls ``create_tool``, which falls through to the parent
        on miss — a broken populator surfaces immediately on first tool
        load instead of degrading silently.
        """
        log.info("CachedToolBox: running populator inline to backfill the index")
        populate_store_inline(self.app.config, app=self.app)

    def _index_versions_for(self, tool_id: str) -> list[str]:
        """Return every offered version of ``tool_id`` in the index.

        Hooked into ``CachedLineageMap.versions_for`` so a lineage lookup
        sources its data straight from ``_tool_index.configured_versions``.
        Empty list (no versions) tells the lineage map to fall through to
        the standard ``LineageMap.get`` toolbox path.

        For shed-installed tools the index keys each entry on the full
        toolshed guid (e.g. ``toolshed.../fastp/0.20.1+galaxy0``), so a
        single id maps to a single version. Lineage merging in
        ``ToolSection.copy(merge_tools=True)`` needs *every* version with
        the same versionless guid to deduplicate older revisions out of
        a panel view (e.g. ``test_only_latest_version_in_panel_fastp``
        expects two installed fastp revisions to render as one
        latest-version entry). Eager achieves this via
        ``_tools_by_old_id``; the store index needs to walk sibling
        entries that share the versionless prefix.
        """
        if self._tool_index is None:
            return []
        versions = list(self._tool_index.configured_versions(tool_id).keys())
        result = [v for v in versions if v]
        if is_shed_guid(tool_id):
            versionless = remove_version_from_guid(tool_id)
            if versionless:
                for entry_id, version in self._guid_sibling_versions().get(versionless, ()):
                    if entry_id != tool_id and version not in result:
                        result.append(version)
        return result

    def _guid_sibling_versions(self) -> dict[str, list[tuple[str, str]]]:
        """Versionless guid → ``(entry_id, version)`` of every indexed sibling.

        ``_index_versions_for`` used to prefix-scan all index entries per
        lineage lookup; the EDAM panel views resolve a lineage per shed
        tool, which made boot quadratic in installed-tool count (~11k
        scans over ~9k entries profiled as the single largest toolbox
        cost). Keyed on index identity *and* entry count — reloads swap
        the ``ToolIndex`` object, while registrations and removals mutate
        membership in place; in-place removals additionally reset the
        cache explicitly (a pop-then-add could keep the count stable).
        """
        index = self._tool_index
        if index is None:
            return {}
        cached = self._guid_sibling_versions_cache
        if cached is not None and cached[0] is index and cached[1] == len(index.entries):
            return cached[2]
        siblings: dict[str, list[tuple[str, str]]] = {}
        for entry_id, entry in index.entries.items():
            if "/repos/" not in entry_id or not entry.version:
                continue
            versionless = remove_version_from_guid(entry_id)
            if versionless:
                siblings.setdefault(versionless, []).append((entry_id, entry.version))
        self._guid_sibling_versions_cache = (index, len(index.entries), siblings)
        return siblings

    def _rebuild_shed_short_id_map(self) -> None:
        """Walk the index and rebuild short-id → guid mappings for shed installs.

        Called from ``__init__`` (after the index is loaded from the store)
        and from ``_prune_orphaned_shed_entries`` (after pruning), so the
        map stays consistent with whatever is currently in
        ``self._tool_index.entries``.
        """
        self._shed_short_id_to_guids.clear()
        if self._tool_index is None:
            return
        for entry_id in self._tool_index.entries.keys():
            short_id = short_tool_id(entry_id)
            if short_id != entry_id:
                self._shed_short_id_to_guids.setdefault(short_id, set()).add(entry_id)

    # === Override get_tool for lazy loading ===

    @overload
    def get_tool(
        self,
        tool_id: str | None = None,
        tool_version: str | None = None,
        tool_uuid: UUID | str | None = None,
        get_all_versions: Literal[False] = False,
        exact: bool | None = False,
        user: Optional["User"] = None,
    ) -> ToolLike | None: ...

    @overload
    def get_tool(
        self,
        tool_id: str | None = None,
        tool_version: str | None = None,
        tool_uuid: UUID | str | None = None,
        get_all_versions: Literal[True] = True,
        exact: bool | None = False,
        user: Optional["User"] = None,
    ) -> list[ToolLike]: ...

    def get_tool(
        self,
        tool_id: str | None = None,
        tool_version: str | None = None,
        tool_uuid: UUID | str | None = None,
        get_all_versions: bool | None = False,
        exact: bool | None = False,
        user: Optional["User"] = None,
    ) -> ToolLike | None | list[ToolLike]:
        """
        Get a tool, loading from store on-demand if needed.

        Overrides ToolBox.get_tool to implement lazy loading.
        """
        if tool_id is None and tool_uuid is None:
            raise RequestParameterInvalidException("get_tool cannot be called with both tool_id and tool_uuid as None")

        # Handle UUID lookup
        if tool_uuid:
            if user:
                unprivileged_tool = self.get_unprivileged_tool_or_none(user, tool_uuid=tool_uuid)
                if unprivileged_tool:
                    return [unprivileged_tool] if get_all_versions else unprivileged_tool
            tool_uuid = tool_uuid if isinstance(tool_uuid, UUID) else UUID(tool_uuid)
            tool_from_uuid = self._get_tool_by_uuid(tool_uuid)
            if tool_from_uuid is None:
                raise ObjectNotFound(f"Failed to find a tool with uuid [{tool_uuid}]")
            # A uuid names one tool: looking it up again by its id could
            # return an indexed tool that shares the id.
            return [tool_from_uuid] if get_all_versions else tool_from_uuid

        assert tool_id

        if tool_version:
            tool_version = str(tool_version)

        if get_all_versions and exact:
            raise RequestParameterInvalidException(
                "get_tool cannot be called with both get_all_versions and exact as True"
            )

        # Check if we have this tool in our index
        if self._tool_index and tool_id in self._tool_index.entries:
            if get_all_versions:

                def _ver_key(v: str):
                    # ``galaxy.tool_util.version.parse_tool_version`` matches what
                    # the eager ToolLineage uses to order versions and
                    # tolerates non-numeric segments (e.g. ``"1.0.0+galaxy0"``)
                    # via ``LegacyVersion`` fallback.
                    try:
                        return (0, parse_tool_version(v))
                    except Exception:
                        return (1, v)

                # A shed guid names one version; its lineage spans every
                # guid sharing the versionless prefix.
                lineage_ids = [tool_id]
                versionless = remove_version_from_guid(tool_id) if is_shed_guid(tool_id) else None
                if versionless:
                    for sibling_id, _ in self._guid_sibling_versions().get(versionless, ()):
                        if sibling_id not in lineage_ids:
                            lineage_ids.append(sibling_id)
                version_entries = [
                    entry
                    for lineage_id in lineage_ids
                    for entry in self._tool_index.configured_versions(lineage_id).values()
                ]
                version_entries.sort(key=lambda entry: _ver_key(entry.version or ""))
                if version_entries:
                    return [self._cached_tool_for_entry(entry) for entry in version_entries]
            else:
                entry = self._tool_index.get_configured(tool_id, tool_version)
                if entry is not None:
                    return self._cached_tool_for_entry(entry)
                # Match eager behavior: inexact version misses use the default
                # tool so workflow safe-version migration can run; exact
                # requests must still report the requested version missing.
                if tool_version and not exact:
                    default_entry = self._tool_index.entries.get(tool_id)
                    if default_entry is not None:
                        return self._cached_tool_for_entry(default_entry)

        # Cached shed installs need their own short-id lookup and version sort.
        if self._tool_index and self._shed_short_id_to_guids and tool_id in self._shed_short_id_to_guids:
            candidates: list[tuple[tuple[int, Any], ToolLike]] = []
            guids = sorted(self._shed_short_id_to_guids[tool_id])
            entries = [self._tool_index.get_configured(guid, tool_version) for guid in guids]
            if tool_version and not exact and not any(entries):
                # Inexact requests may use a default version, but only when no
                # guid has the requested one.
                entries = [self._tool_index.entries.get(guid) for guid in guids]
            for entry in entries:
                if entry is not None:
                    cached = self._cached_tool_for_entry(entry)
                    ver_key: tuple[int, Any]
                    try:
                        ver_key = (0, parse_tool_version(cached.version or "0"))
                    except Exception:
                        ver_key = (1, cached.version or "")
                    candidates.append((ver_key, cached))
            if candidates:
                candidates.sort(key=lambda pair: pair[0])
                if get_all_versions:
                    return [t for _, t in candidates]
                return candidates[-1][1]

        # Fall back to parent implementation for tools not in our index
        # (dynamic tools, data manager tools, etc.)
        if get_all_versions:
            return super().get_tool(
                tool_id=tool_id,
                tool_version=tool_version,
                get_all_versions=True,
                exact=exact,
                user=user,
            )
        return super().get_tool(
            tool_id=tool_id,
            tool_version=tool_version,
            get_all_versions=False,
            exact=exact,
            user=user,
        )

    # === create_tool seam: return CachedTool stub when the index already has the source ===

    def load_hidden_tool(self, config_file, **kwds):
        """Stamp the data manager's registry id before the load resolves.

        ``DataManager._load_tool`` is the only caller passing
        ``data_manager_id``, and it loads with ``use_cached=True`` — a
        ``ToolCache`` hit (e.g. the install-time materialization in
        ``get_repository_tools_tups`` caches the parsed tool) would skip
        ``create_tool`` and with it the stamping the job-time materialise
        depends on. Stamping off the index entry here covers both paths.
        """
        if data_manager_id := kwds.get("data_manager_id"):
            entry = self._resolve_index_entry(config_file, kwds.get("guid"))
            if entry is not None:
                self._stamp_data_manager_id(entry, data_manager_id)
        return super().load_hidden_tool(config_file, **kwds)

    @contextmanager
    def batch_index_writes(self) -> Iterator[None]:
        """Persist the entries stamped inside the block in one store write.

        Each persisted entry rewrites the whole index, so stamping every data
        manager one by one after an upgrade took minutes at startup.
        """
        if self._deferred_index_entries is not None:
            yield
            return
        self._deferred_index_entries = {}
        try:
            yield
        finally:
            entries, self._deferred_index_entries = list(self._deferred_index_entries.values()), None
            if entries and self._store is not None:
                try:
                    self._store.update_index_entries(entries)
                except Exception as e:
                    log.warning("Persisting data_manager_id for %d index entries raised: %s", len(entries), e)

    def _stamp_data_manager_id(self, entry: ToolIndexEntry, data_manager_id: str) -> None:
        """Record the data manager's registry id on the entry (and its per-version twin) and persist.

        ``DataManager._load_tool`` passes ``DataManager.id``, the key
        ``exec_after_process`` looks the manager up by, so it replaces
        whatever id the entry was indexed with.
        """
        if entry.data_manager_id == data_manager_id:
            return
        entry.data_manager_id = data_manager_id
        if self._tool_index is not None:
            # After a reload the default and per-version maps hold distinct
            # objects; the job-time materialise resolves through the
            # per-version map, so stamp its twin too.
            twin = self._tool_index.entries_by_version.get(entry.id, {}).get(entry.version or "")
            if twin is not None and twin is not entry:
                twin.data_manager_id = data_manager_id
        if self._deferred_index_entries is not None:
            self._deferred_index_entries[(entry.id, entry.version or "")] = entry
        elif self._store is not None:
            try:
                self._store.update_index_entry(entry)
            except Exception as e:
                log.warning("Persisting data_manager_id for %s raised: %s", entry.id, e)
        # A Tool materialised before the registry id was known (the install-time
        # parse in ``get_repository_tools_tups``) carries the fallback id;
        # drop it so the next materialise rebuilds from the stamped entry.
        self._purge_tool_object_cache(entry.id)

    def create_tool(
        self, config_file, apply_patches: bool = True, tool_shed_repository=None, guid=None, **kwds
    ) -> "Tool":
        """Return a :class:`CachedTool` for every indexed tool source.

        The populator (cold-start in :meth:`_init_tools_from_configs`, shed
        installs via ``tool_panel_manager.add_to_tool_panel``) is the single
        writer of the index. Hidden lib tools (``set_metadata_tool.xml``,
        ``data_fetch``, history import/export) are indexed via
        ``galaxy.tools.special_tools.hidden_lib_tool_paths``, so the
        post-boot ``load_hidden_lib_tool`` calls resolve through the seam
        too. A miss for a file that exists on disk self-heals through a
        single-path populate (:meth:`_populate_adhoc_path`) — shed installs
        load cloned tools during metadata generation, before any conf is
        persisted. A miss for anything else is a contract failure and
        raises.

        The index has no entry for a tool refused for an unreadable patch
        file, so the eager parse raises for it, and ``apply_patches=False``
        (see :meth:`load_tool_for_config`) always parses the file.
        """
        if not apply_patches:
            return super().create_tool(
                config_file, apply_patches=False, tool_shed_repository=tool_shed_repository, guid=guid, **kwds
            )
        entry = self._resolve_index_entry(config_file, guid)
        if entry is None and config_file is not None and os.path.exists(str(config_file)):
            # The file is real but the index doesn't know it. The main
            # legitimate path here is a shed install: metadata generation
            # (``installed_repository_metadata_manager.get_repository_tools_tups``)
            # loads the freshly cloned tools *before* ``add_to_tool_panel``
            # persists the conf and populates. Populate this one path —
            # still through the single-writer populator — and retry.
            entry = self._populate_adhoc_path(str(config_file), guid)
        if entry is None:
            if config_file is not None and os.path.exists(str(config_file)):
                log.warning(
                    "CachedToolBox.create_tool: no index entry for %s after ad-hoc populate; parsing eagerly",
                    config_file,
                )
                return super().create_tool(config_file, tool_shed_repository=tool_shed_repository, guid=guid, **kwds)
            raise RuntimeError(
                "CachedToolBox.create_tool: no index entry for "
                f"(config_file={config_file!r}, guid={guid!r}). The populator "
                "owns the index — run scripts/tool_source/populate_store.py "
                "or, for a new Galaxy-internal lib tool, add it to "
                "galaxy.tools.special_tools.hidden_lib_tool_paths()."
            )
        if data_manager_id := kwds.get("data_manager_id"):
            # ``DataManager._load_tool`` hands ``DataManager.id`` through
            # ``load_hidden_tool``. Entries minted before any data manager
            # conf covered this tool (install-time self-heal) don't carry
            # it, and the materialise path must restore it or
            # ``DataManagerTool.exec_after_process`` falls back to the tool
            # id and misses the registry. Persist so job-handler processes
            # materialising from the shared index see it too.
            self._stamp_data_manager_id(entry, data_manager_id)
        # The eager initialization pipeline is typed around Tool, but only
        # consumes the indexed ToolLike surface before registering the entry.
        return cast("Tool", self._cached_tool_for_entry(entry))

    def _remove_tools_loaded_from(self, config_file: StrPath) -> None:
        """Also drop the refused file's stubs and materialized tools; the populate dropped its index entries."""
        with self.app._toolbox_lock:
            super()._remove_tools_loaded_from(config_file)
            from_path = self._loaded_from(config_file)
            for key in [key for key, stub in self._cached_tools.items() if from_path(stub)]:
                del self._cached_tools[key]
            with self._cache_lock:
                for cache_key in [key for key, tool in self._tool_object_cache.items() if from_path(tool)]:
                    self._tool_object_cache.pop(cache_key, None)

    def _loaded_from(self, config_file: StrPath) -> Callable[[Any], bool]:
        """Stubs hold the indexed path. Tools built from a stored source hold none, so match those by the id and
        version last stored for the file."""
        path = os.path.abspath(config_file)
        paths = {path, os.path.realpath(config_file)}
        stored = self._store.get_by_source_path(path) if self._store is not None else None

        def from_path(tool: Any) -> bool:
            if tool.config_file:
                return tool.config_file in paths
            return stored is not None and tool.id == stored.tool_id and stored.tool_version in (None, "", tool.version)

        return from_path

    def adopt_data_manager_tools(self, data_manager_tools: dict[str, "Tool"]) -> None:
        """Building this toolbox from the index doesn't load refused tools, so find the refused data managers first."""
        if self.app.tool_patches is not None:
            # Typed as eager tools, but the previous toolbox registered stubs.
            tools: list[Any] = list(data_manager_tools.values())
            for tool in tools:
                path = tool.config_file
                if not isinstance(tool, CachedTool) or not path or os.path.abspath(path) in self._index_source_paths():
                    continue
                try:
                    self.load_tool(path, guid=tool.guid, data_manager_id=tool._entry.data_manager_id)
                except UnreadableToolPatchError as e:
                    log.error("%s", e)
                except Exception as e:
                    log.warning("Loading data manager tool %s for the new toolbox raised: %s", tool.id, e)
        super().adopt_data_manager_tools(data_manager_tools)

    def _cached_tool_for_entry(self, entry: ToolIndexEntry) -> CachedTool:
        key = (entry.id, entry.version or "")
        cached = self._cached_tools.get(key)
        if cached is not None:
            if cached._entry is not entry:
                cached.replace_entry(entry)
            return cached
        cached = CachedTool(
            entry,
            materialize_callback=self._materialize_for_cached_tool,
            is_admin_user=self.app.config.is_admin_user,
            preserve_python_environment=self.app.config.preserve_python_environment,
            url_prefix=self.app.config.galaxy_url_prefix,
        )
        if hasattr(self, "_lineage_map"):
            cached._lineage = self._lineage_map.get(entry.id) or self._lineage_map.register(cached)  # type: ignore[arg-type]
        self._cached_tools[key] = cached
        return cached

    def load_tool_from_cache(self, config_file, recover_tool: bool = False):
        """Skip Galaxy's disk-backed ``ToolCache``.

        The index + LRU + content-addressed store already plays that role.
        Returning ``None`` keeps ``load_tool`` honest — every call lands in
        ``create_tool``, where the seam can decide stub vs real.
        """
        return None

    def add_tool_to_cache(self, tool, config_file) -> None:
        """Bypass the disk ``ToolCache`` — see :meth:`load_tool_from_cache`."""
        return None

    def _populate_adhoc_path(self, config_file: str, guid: str | None) -> ToolIndexEntry | None:
        """Index a single on-disk tool file that no conf covers yet.

        Runs the partial populator for the path (threading the guid so the
        entry is keyed like its eventual conf-driven replacement), reloads
        the index, and retries resolution. Returns the entry, or ``None``
        when the populator couldn't index the file either.
        """
        path = os.path.abspath(config_file)
        log.info("CachedToolBox: index miss for existing file %s — populating ad hoc (guid=%s)", path, guid)
        try:
            self.index_tool_files({path: guid})
        except Exception as e:
            log.warning("Ad-hoc populate for %s raised: %s", path, e)
            return None
        return self._resolve_index_entry(config_file, guid)

    def index_tool_files(self, path_guids: Mapping[str, str | None]) -> None:
        """Index on-disk tool files that no conf covers yet, in one populate.

        ``path_guids`` maps absolute tool file paths to their shed guid (or
        ``None``). A shed install loads all of a repository's tools before
        their conf entries exist; indexing them together costs one populate,
        one ``reload_tool_source_cache`` broadcast and one index reload, where
        a per-tool index miss pays each of those once per tool.

        Every file is parsed: a repository update rewrites its tools in place,
        possibly only in imported macro files. The populate writes the index,
        broadcasts and reloads only when an entry changed, so a metadata reset
        of an indexed repository costs one parse per tool.

        The index is also reloaded when this toolbox's copy lags the store for
        one of the paths. Another populate may already have written the new
        entry, for example the install's own populate while a concurrent
        toolbox reload built this toolbox from the file mid-update. Then this
        populate has nothing to write, and keeping the copy would serve a hash
        the store no longer holds.
        """
        existing = {path: guid for path, guid in path_guids.items() if os.path.exists(path)}
        if not existing:
            return
        stats = populate_for_paths(
            self.app.config,
            list(existing),
            path_guids=existing,
            incremental=False,
            app=self.app,
        )
        if self._store is not None and (stats.get("indexes_written") or self._index_lags_store(existing)):
            self._store.invalidate_index_cache()
            self._tool_index = self._store.load_index() or ToolIndex()
            self._rebuild_shed_short_id_map()

    def _index_lags_store(self, paths: Iterable[str]) -> bool:
        """Whether one of ``paths`` has in-memory entries but none with the store's hash.

        Matched by ``source_path``, as ``_stored_source_for_entry`` does: store rows keep the raw version.
        """
        assert self._store is not None
        index = self._tool_index
        if index is None:
            return False
        stored_hashes: dict[str, str] = {}
        for path in paths:
            stored = self._store.get_by_source_path(path)
            if stored is not None:
                stored_hashes[path] = stored.hash
        if not stored_hashes:
            return False
        held_hashes: dict[str, set[str]] = {}
        for entry in index.iter_entries():
            if entry.source_path in stored_hashes:
                held_hashes.setdefault(entry.source_path, set()).add(entry.source_hash)
        return any(stored_hashes[path] not in hashes for path, hashes in held_hashes.items())

    def _index_source_paths(self) -> set[str]:
        """Every ``source_path`` the current in-memory index covers.

        Cached against the identity of ``_tool_index``, so any reload
        (which always assigns a fresh ``ToolIndex``) refreshes it without
        reset plumbing. In-place entry removals can leave a stale extra
        path here — that only skips one stat for a tool ``create_tool``
        will then resolve or self-heal, so it is harmless.
        """
        index = self._tool_index
        if index is None:
            return set()
        cached = self._index_source_paths_cache
        if cached is not None and cached[0] is index:
            return cached[1]
        paths = {entry.source_path for entry in index.iter_entries() if entry.source_path}
        self._index_source_paths_cache = (index, paths)
        return paths

    def _tool_file_on_disk(self, path: str) -> bool:
        """Answer the eager walk's existence gate from the index.

        The populator established existence when it stored the source, and
        materialisation reads the raw source from the store, not the file —
        so for an index-covered tool the per-tool stat proves nothing and,
        on a CVMFS-resident shed conf, costs minutes of boot time.
        """
        if os.path.abspath(path) in self._index_source_paths():
            return True
        return os.path.exists(path)

    def _missing_repository_log_level(self, path: str) -> int:
        """Index-covered shed tools expectedly lack install-DB rows.

        A conf-provided repository (CVMFS shed conf) is never installed
        through the install database, so the eager warning would repeat
        for every one of its tools on every boot.
        """
        if os.path.abspath(path) in self._index_source_paths():
            return logging.DEBUG
        return logging.WARNING

    def _resolve_index_entry(self, config_file, guid: str | None) -> ToolIndexEntry | None:
        """Find a matching index entry for the (config_file, guid) pair, or ``None``."""
        if self._tool_index is None:
            return None
        # Shed install: guid is authoritative — keyed identically in the index.
        if guid:
            entry = self._tool_index.entries.get(guid)
            if entry is not None:
                return entry
        if config_file is None:
            return None
        config_file_str = os.path.abspath(str(config_file))
        # Exact source-path lookup against the store; ``source_path`` is set
        # by the bootstrap and the shed-install persistence hook.
        if self._store is not None:
            try:
                stored = self._store.get_by_source_path(config_file_str)
            except Exception as e:
                log.debug("get_by_source_path raised for %s: %s", config_file_str, e)
                stored = None
            if stored is not None and stored.tool_id:
                # Honor the stored source's *version* — multi-version tools
                # (same ``<tool id=foo>`` across two files at different
                # ``<tool version=...>``) have one StoredToolSource per file,
                # so ``entries.get(tool_id)`` would always hand back the
                # latest and both files would collapse to one CachedTool.
                entry = self._tool_index.get(stored.tool_id, stored.tool_version)
                if entry is not None:
                    return entry
        # No entry: do NOT fall back to parsing the id out of the file —
        # ``entries[id]`` holds only the latest version, which would collapse
        # multi-version conf entries onto one CachedTool. The store's
        # ``source_path`` index is the authoritative key; a miss means the
        # source genuinely isn't persisted yet, so let ``create_tool``'s
        # fallthrough parse and ``_persist_tool_source`` write it.
        return None

    def _materialize_for_cached_tool(self, entry: ToolIndexEntry, reason: MaterializationReason) -> "Tool":
        if self._tool_index is not None:
            versions = self._tool_versions_by_id.setdefault(entry.id, {})
            # Only the offered versions: an exact lookup falls through to this
            # registry, so a storage-only sibling here would be served.
            for version, sibling_entry in self._tool_index.configured_versions(entry.id).items():
                versions[version] = self._cached_tool_for_entry(sibling_entry)  # type: ignore[assignment]
        return self._load_tool_on_demand(entry, reason)

    def materialize_tool(self, tool: ToolLike, *, reason: MaterializationReasonName) -> "Tool":
        if isinstance(tool, CachedTool):
            return tool.materialize(MaterializationReason(reason))
        return cast("Tool", tool)

    def _stored_source_for_entry(self, entry: ToolIndexEntry) -> StoredToolSource | None:
        """Resolve path-specific source metadata without ambiguous hash lookup."""
        if self._store is None:
            return None
        if entry.source_path is None:
            return self._store.get(entry.source_hash)
        stored = self._store.get_by_source_path(entry.source_path)
        if stored is None or stored.hash != entry.source_hash:
            return None
        return stored

    def _load_tool_on_demand(self, entry: ToolIndexEntry, reason: MaterializationReason) -> "Tool":
        """Return one materialized tool through the bounded, single-flight LRU."""
        cache_key = (entry.id, entry.version or "", entry.source_hash)
        with self._cache_lock:
            cached = self._tool_object_cache.get(cache_key)
            if cached is not None:
                return cached

        materialization_lock = self._materialization_locks[hash(cache_key) % len(self._materialization_locks)]
        with materialization_lock:
            with self._cache_lock:
                cached = self._tool_object_cache.get(cache_key)
                if cached is not None:
                    return cached
            if self._store is None:
                raise ToolMaterializationError(entry.id, "tool source store is unavailable")
            try:
                stored = self._stored_source_for_entry(entry)
            except Exception as exc:
                raise ToolMaterializationError(entry.id, "stored source lookup failed") from exc
            if stored is None and entry.source_path and os.path.exists(entry.source_path):
                # The index references this tool but the store row is gone (a
                # wiped or externally rebuilt store). The file is still on
                # disk, so self-heal through the single-writer populator and
                # retry — the same recovery ``create_tool`` performs for an
                # index miss.
                healed = self._populate_adhoc_path(entry.source_path, entry.id if is_shed_guid(entry.id) else None)
                if healed is not None:
                    entry = healed
                    cache_key = (entry.id, entry.version or "", entry.source_hash)
                    stored = self._stored_source_for_entry(entry)
            if stored is None:
                raise ToolMaterializationError(
                    entry.id,
                    f"indexed source is missing (path={entry.source_path!r}, hash={entry.source_hash!r})",
                )
            try:
                tool = self._create_tool_from_stored_source(stored, entry=entry)
            except Exception as exc:
                raise ToolMaterializationError(entry.id, "stored source could not be parsed") from exc
            log.debug("Materialized tool %s for %s", entry.id, reason.value)
            with self._cache_lock:
                current = self._tool_index.get(entry.id, entry.version) if self._tool_index is not None else None
                if current is not None and current.source_hash == entry.source_hash:
                    self._tool_object_cache[cache_key] = tool
            return tool

    def _create_tool_from_stored_source(self, stored: StoredToolSource, entry: ToolIndexEntry | None = None) -> "Tool":
        """Create a Tool object from stored source.

        The single chokepoint for promoting a stub to a real ``Tool`` at runtime.
        """
        self._cached_materialize_count += 1
        tool_source = get_tool_source(
            raw_tool_source=stored.raw_source,
            tool_source_class=stored.tool_source_class,
        )
        # When the stored source's ``tool_id`` is a toolshed guid (set by
        # the cached-toolbox shed install path), pass it as ``guid`` to the Tool
        # constructor so ``Tool.id`` becomes the guid — matching what the
        # eager toolbox does and what callers consult via ``has_tool``
        # / ``get_tool`` and the ``_tools_by_id`` registry.
        kwds: dict[str, Any] = {"tool_dir": stored.tool_dir}
        if entry and entry.data_manager_id:
            # The registry is keyed by ``DataManager.id`` (the conf guid,
            # else its id), which may differ from the tool XML id.
            # ``DataManagerTool.__init__`` falls back to the tool id when
            # the kwd is missing and ``exec_after_process`` then can't find
            # the manager — eager threads this through ``load_hidden_tool``.
            kwds["data_manager_id"] = entry.data_manager_id
        if stored.tool_id and is_shed_guid(stored.tool_id):
            kwds["guid"] = stored.tool_id
            # ``ToolConfRepository`` (lib/galaxy/tool_util/toolbox/base.py:87)
            # is the same namedtuple stub the eager pipeline hands the Tool
            # ctor for shed tools whose install-DB row hasn't materialised
            # yet — see ``AbstractToolBox.get_tool_repository_from_xml_item``.
            # ``Tool.populate_tool_shed_info`` reads the scalar fields, all
            # on ``ToolIndexEntry``, and keeps the stub as the
            # ``tool_shed_repository`` fallback; building the stub
            # directly avoids a per-materialise install-DB round-trip.
            # ``installed_tool_dependencies`` readers get ``[]`` — same
            # shape the eager pre-install code path produces.
            if entry and not entry.is_local and entry.tool_shed:
                kwds["tool_shed_repository"] = ToolConfRepository(
                    tool_shed=entry.tool_shed,
                    name=entry.repository_name,
                    owner=entry.repository_owner,
                    installed_changeset_revision=entry.changeset_revision,
                    changeset_revision=entry.changeset_revision,
                    tool_dependencies_installed_or_in_error=[],
                    repository_path=None,
                    tool_path=stored.tool_dir,
                )
        # The stored source is already patched; its patch state lives on the index entry.
        tool_source.patch_state = entry.patch if entry else None
        return create_tool_from_source(self.app, tool_source, **kwds)

    def invalidate_index_cache(self) -> None:
        """Drop cached tool index so the next read picks up out-of-band updates.

        Wired to the ``reload_tool_source_cache`` queue-worker control
        message: a populator on another host (or another Galaxy process)
        writes new sources/index to the shared store, then publishes
        the message — every process calls this method to re-read the
        index. The per-process LRU of materialized ``Tool`` objects
        stays warm because content-addressed sources can't go stale
        for a given hash.
        """
        if self._store is None:
            return
        # Serialize against ``remove_tool_by_id``: an uninstall pops the
        # tool from every in-memory registry and then persists the index
        # removal. Every populate broadcasts an invalidation, so without
        # the lock a queue-worker invalidation can interleave — it reloads
        # the pre-removal index and re-registers the just-removed tool as
        # a stub (observed as test_repository_uninstall resurrecting the
        # tool right after the install's own broadcast).
        with self.app._toolbox_lock:
            try:
                self._store.invalidate_index_cache()
            except Exception as e:
                log.debug(f"Store invalidate_index_cache raised: {e}")
            previous_ids = set(self._tool_index.entries) if self._tool_index is not None else set()
            previous_hashes = self._index_entry_hashes()
            loaded = self._store.load_index()
            self._tool_index = loaded if loaded is not None else ToolIndex()
            # Index just changed under us — refresh the short-id map so
            # peer-process installs (which only update the persisted index)
            # are reachable via short-id lookups in this process.
            self._rebuild_shed_short_id_map()
            # Wire newly-indexed entries (e.g. shed-install partial updates
            # from a peer process) into this process's in-memory registries
            # as ``CachedTool`` stubs. Without this, ``/api/tools`` would
            # return the new ids only after the next full toolbox boot.
            self._register_new_index_entries_as_stubs()
            # Reconcile content edits: an id present in both indexes but with
            # a different ``source_hash`` under the same version was edited in
            # place and re-indexed by the ``populate_store.py --watch``
            # populator. Content-addressed sources can't stale a *hash*, but
            # the per-process LRU and ``_tools_by_id`` are keyed by
            # id/version, so a warm cache would keep serving the pre-edit
            # ``Tool``. Evict the cached/materialised objects for those ids so
            # the next access re-materialises from the new source. Internal
            # and dynamic tools never enter the index, so they are untouched.
            for tool_id, versions in self._tool_index.entries_by_version.items():
                old_hashes = previous_hashes.get(tool_id)
                if not old_hashes:
                    continue
                if not any(v in old_hashes and old_hashes[v] != entry.source_hash for v, entry in versions.items()):
                    continue
                default_entry = self._tool_index.entries.get(tool_id)
                if default_entry is not None:
                    try:
                        self._refresh_changed_entry(tool_id, default_entry)
                    except Exception as e:
                        log.warning("Refreshing content-changed index entry %s raised: %s", tool_id, e)
            # A version leaves the offered set when a re-index drops it, or
            # when a conf change leaves it indexed only as a storage-only file.
            for tool_id, old_hashes in previous_hashes.items():
                if tool_id not in self._tool_index.entries_by_version:
                    continue
                offered = self._tool_index.configured_versions(tool_id)
                removed = [version for version in old_hashes if version not in offered]
                if removed:
                    try:
                        self._remove_versions_in_memory(tool_id, removed)
                    except Exception as e:
                        log.warning("Reconciling removed versions of %s raised: %s", tool_id, e)
            # Reconcile removals: an id the previous index carried but the
            # reloaded one doesn't was removed by a peer process (uninstall).
            # Registration above is add/update-only, so without this pop the
            # stale stub would keep serving via the eager ``get_tool``
            # fall-through. Diffing the two indexes keeps this scoped to
            # store-backed tools — internal and dynamic tools never enter
            # the index, so they are untouched.
            for tool_id in previous_ids - set(self._tool_index.entries):
                if tool_id not in self._tools_by_id:
                    continue
                try:
                    self._remove_tool_in_memory(tool_id)
                except Exception as e:
                    log.warning("Reconciling peer-removed index entry %s raised: %s", tool_id, e)
            # Stubs took new entries in place, bypassing register_tool; their payloads rebuild without parsing.
            self._invalidate_tool_caches()

    def _register_new_index_entries_as_stubs(self) -> None:
        """For every index entry not yet in ``_tools_by_id``, build a
        ``CachedTool`` stub, slot it into the toolbox registries, and place it
        under its declared panel section.

        Mirrors what the eager walk does at boot for each ``<tool>`` element,
        but for a single entry already fully described by the populator.
        """
        if self._tool_index is None:
            return
        for tool_id, entry in self._tool_index.entries.items():
            # ``Any``: the registry is typed for real Tools but holds
            # CachedTool stubs on this toolbox (same duck-typing as create_tool).
            existing: Any = self._tools_by_id.get(tool_id)
            if existing is not None:
                if isinstance(existing, CachedTool) and existing._entry is not entry:
                    # Refresh the stub in place — the panel and registries
                    # hold this object, and the reloaded index may carry an
                    # enriched entry (e.g. the conf-driven populate after a
                    # shed install adds repository metadata the install-time
                    # ad-hoc entry lacked). ``_overrides`` survive.
                    existing.replace_entry(entry)
                continue
            try:
                self._register_cached_entry(entry)
            except Exception as e:
                log.warning("Failed to register new index entry %s: %s", tool_id, e)

    def _index_entry_hashes(self) -> dict[str, dict[str, str]]:
        """Snapshot ``{tool_id: {version: source_hash}}`` of the current index.

        Captured before an :meth:`invalidate_index_cache` reload so the reload
        can spot ids whose source changed under a stable id+version — the
        signal a content-addressed source can't carry on its own once it is
        cached under an id/version key.
        """
        result: dict[str, dict[str, str]] = {}
        if self._tool_index is None:
            return result
        for tool_id, versions in self._tool_index.entries_by_version.items():
            result[tool_id] = {version: entry.source_hash for version, entry in versions.items()}
        return result

    def _refresh_changed_entry(self, tool_id: str, entry: ToolIndexEntry) -> None:
        """Evict parsed state and update the stable proxy for ``tool_id``."""
        self._purge_tool_object_cache(tool_id)
        proxy = self._cached_tool_for_entry(entry)
        proxy.replace_entry(entry)
        self._tools_by_id[tool_id] = proxy  # type: ignore[assignment]
        self._tool_versions_by_id.setdefault(tool_id, {})[entry.version or ""] = proxy  # type: ignore[assignment]

    def _register_cached_entry(self, entry: ToolIndexEntry, place_in_panel: bool = True) -> "CachedTool":
        """Slot the stable metadata proxy for ``entry`` into toolbox registries."""
        stub = self._cached_tool_for_entry(entry)
        tool_id = entry.id
        self._tools_by_id[tool_id] = stub  # type: ignore[assignment]
        version = entry.version
        self._tool_versions_by_id.setdefault(tool_id, {})[version or ""] = stub  # type: ignore[assignment]
        # Register the old-id bucket even when ``old_id == tool_id`` — the
        # eager ``__add_tool`` does, and ``remove_tool_by_id`` unconditionally
        # removes from the bucket, so skipping it here would KeyError a later
        # removal of this stub.
        if old_id := stub.old_id:
            bucket = self._tools_by_old_id.setdefault(old_id, [])
            if not any(t.id == tool_id for t in bucket):
                bucket.append(stub)  # type: ignore[arg-type]
        if entry.uuid:
            self._tools_by_uuid[UUID(entry.uuid)] = stub  # type: ignore[assignment]
        # Lineage: CachedLineageMap builds it from configured_versions, which the
        # populator wrote on the previous step, so .get() returns the right
        # ToolLineage; register() is the fallback for an as-yet-unseen id.
        stub._lineage = self._lineage_map.get(tool_id) or self._lineage_map.register(stub)  # type: ignore[arg-type]
        if not place_in_panel or not entry.in_panel:
            return stub
        # Place into the panel. The populator stamped panel_section_id /
        # panel_section_name onto the entry; create the ToolSection if it
        # doesn't already exist (peer-process install of the first tool in
        # a new section).
        self._place_stub(stub, entry.panel_section_id, entry.panel_section_name, hidden=False)
        return stub

    def _place_stub(
        self,
        stub: "CachedTool",
        section_id: str | None,
        section_name: str | None,
        hidden: bool,
    ) -> None:
        """Slot ``stub`` into the live and integrated tool panels.

        The integrated panel gets every placement, hidden included — the
        eager ``__add_tool`` always records walked conf tools there. It is
        the panel ``_load_tool_panel_views`` renders EDAM/static views from
        and ``_save_integrated_tool_panel`` persists, so a boot that skips
        the conf walk must fill it or every panel view renders empty.
        """
        self._place_stub_in_integrated_panel(stub, section_id, section_name)
        if hidden:
            return
        tool_id = stub.id
        if section_id:
            section = self._tool_panel.get_or_create_section(section_id, section_name or section_id)
            section.elems.append_tool(stub)
            self._tool_panel.record_section_for_tool_id(tool_id, section_id, section.name)
        else:
            self._tool_panel[f"tool_{tool_id}"] = stub

    def _place_stub_in_integrated_panel(
        self,
        stub: "CachedTool",
        section_id: str | None,
        section_name: str | None,
    ) -> None:
        tool_id = stub.id
        if section_id:
            integrated_section = self._integrated_tool_panel.get_or_create_section(
                section_id, section_name or section_id
            )
            integrated_section.elems[f"tool_{tool_id}"] = stub
        else:
            self._integrated_tool_panel[f"tool_{tool_id}"] = stub

    def close(self) -> None:
        """Drop in-memory state at app shutdown.

        Release the LRU cache, ``ToolIndex`` reference, and store link before
        a replacement boot wires a fresh toolbox. Idempotent; safe to call
        more than once.
        """
        with self._cache_lock:
            self._tool_object_cache.clear()
        self._cached_tools.clear()
        self._tool_index = None
        self._store = None
        # ``ToolLineage.lineages_by_id`` is class-level, so reset it on
        # shutdown before the next toolbox rebuilds from its index.
        ToolLineage.reset()
        # ``_tools_by_id`` and friends still get GC'd when the surrounding
        # app object drops. We don't clear them here because the eager
        # parent's shutdown sequence may still iterate them.

    def remove_tool_by_id(self, tool_id: str, remove_from_panel: bool = True):
        """Also drop the tool from the store index + LRU cache.

        ``AbstractToolBox.remove_tool_by_id`` only deletes from
        ``_tools_by_id``. In the cached-toolbox path that's not enough — ``get_tool``
        re-loads the tool from ``_tool_index`` on the next request, so the
        tool effectively comes back. The eager toolbox doesn't have this
        problem because the tool object isn't created from a serialised
        store. Mirror the deletion across the two backing stores.

        Wrapped in ``app._toolbox_lock`` so registry and persisted-index
        removal remain atomic with toolbox reloads.
        """
        with self.app._toolbox_lock:
            if self._tools_by_id.get(tool_id) is None:
                self.get_tool(tool_id=tool_id)
            if self._store is not None:
                # Persist first. For the common single-store configuration,
                # ``self._tool_index`` and the SQLAlchemy store's cached index
                # are the same object. Mutating the toolbox index first would
                # make ``remove_index_entry`` see an already-absent entry and
                # skip its database write; the next cache invalidation would
                # then reload and resurrect the uninstalled tool.
                try:
                    self._store.remove_index_entry(tool_id)
                except Exception as e:
                    log.warning("Persisting index removal of %s raised: %s", tool_id, e)
            result = self._remove_tool_in_memory(tool_id, remove_from_panel=remove_from_panel)
            if self._store is not None:
                # Installs converge across processes because every populate
                # broadcasts an invalidation; removals must broadcast too or
                # peer web workers keep serving the uninstalled tool until an
                # unrelated populate happens to run.
                # Local import: genuine circularity — galaxy.queue_worker
                # imports CachedToolBox at module level.
                from galaxy.queue_worker import send_control_task

                try:
                    send_control_task(self.app, "reload_tool_source_cache", noop_self=True)
                except Exception as e:
                    log.warning("Broadcasting index removal of %s raised: %s", tool_id, e)
            # A toolbox reload queued before this removal (the conf write of
            # the preceding install) may already have swapped a NEW toolbox
            # into ``app.toolbox``, built from the index as it stood before
            # ``remove_index_entry`` above — with the tool still registered.
            # ``self`` is then the superseded instance and cleaning it alone
            # leaves ``app.toolbox`` serving the uninstalled tool. The swap
            # holds the same lock, so the current object is stable here.
            current = self.app.toolbox
            if current is not self and isinstance(current, CachedToolBox):
                current._remove_tool_in_memory(tool_id, remove_from_panel=remove_from_panel)
        self.app.reindex_tool_search()
        return result

    def _remove_tool_in_memory(self, tool_id: str, remove_from_panel: bool = True):
        """Pop ``tool_id`` from every in-memory registry, panel slot and cache.

        Shared by :meth:`remove_tool_by_id` (which additionally persists the
        index removal and notifies peer processes) and by
        :meth:`invalidate_index_cache`'s reconciliation of entries a peer
        process removed from the persisted index. Caller must hold
        ``app._toolbox_lock``.
        """
        result = super().remove_tool_by_id(tool_id, remove_from_panel=remove_from_panel)
        if self._tool_index is not None:
            self._tool_index.remove_entry(tool_id)
            # In-place membership change on the same ToolIndex object: the
            # identity-keyed sibling-versions cache would otherwise keep
            # serving the removed version to lineage lookups.
            self._guid_sibling_versions_cache = None
        # ``super().remove_tool_by_id`` clears ``_tools_by_id`` but leaves
        # ``_tool_versions_by_id`` and the lineage map intact. ``get_tool``'s
        # fall-through walks lineage versions via ``_tool_from_lineage_version``
        # which reads ``_tool_versions_by_id``, so the tool would otherwise
        # come back from there even after removal.
        self._tool_versions_by_id.pop(tool_id, None)
        if hasattr(self, "_lineage_map"):
            self._remove_from_lineage(tool_id)
        # Drop the complete old-id bucket for this removed index entry.
        self._tools_by_old_id.pop(tool_id, None)
        # The short-id bucket is keyed by ``old_id`` — for a shed guid
        # that's the short tool id, not ``tool_id``. ``super()`` removes
        # from it by object identity only, which misses when the bucket
        # holds an earlier registration (stub or materialised instance)
        # while ``_tools_by_id`` held a fresher one; the leftover then
        # resurrects the uninstalled tool via the eager get_tool
        # fall-through. Scrub every object belonging to this guid, but
        # leave sibling installs (other guids, other versions) alone.
        if (short_id := short_tool_id(tool_id)) != tool_id:
            bucket = self._tools_by_old_id.get(short_id)
            if bucket:
                survivors = [t for t in bucket if t.id != tool_id and t.guid != tool_id]
                if survivors:
                    self._tools_by_old_id[short_id] = survivors
                else:
                    del self._tools_by_old_id[short_id]
        # Mirror the cleanup in our short-id → guid map so a
        # subsequent ``has_tool``/``get_tool`` for the short id
        # doesn't resurrect a removed shed install. Both directions
        # need cleanup: ``tool_id`` may itself be a short id (drop
        # the entry), or it may be a guid (drop it from any short
        # id's set, and remove that short id if its set becomes
        # empty).
        self._shed_short_id_to_guids.pop(tool_id, None)
        for _short, _guids in list(self._shed_short_id_to_guids.items()):
            _guids.discard(tool_id)
            if not _guids:
                del self._shed_short_id_to_guids[_short]
        self._purge_tool_object_cache(tool_id)
        for key in [key for key in self._cached_tools if key[0] == tool_id]:
            del self._cached_tools[key]
        return result

    def _remove_from_lineage(self, tool_id: str) -> None:
        """Drop ``tool_id`` from the lineage map.

        A Tool Shed tool's versions share one lineage, mapped under each
        version's guid and the versionless guid and held by the tool objects.
        Removing one version takes it out of that lineage in place, so lookups
        by the versionless guid still find the remaining versions.
        """
        lineage_map = self._lineage_map.lineage_map
        lineage = lineage_map.pop(tool_id, None)
        versionless = remove_version_from_guid(tool_id)
        if not versionless:
            return
        if not is_shed_guid(tool_id):
            lineage_map.pop(versionless, None)
            return
        lineage = lineage_map.get(versionless, lineage)
        if lineage is None:
            return
        for version in [version for version in lineage.tool_versions if f"{versionless}/{version}" == tool_id]:
            lineage.tool_versions.discard(version)
        if not lineage.tool_versions:
            lineage_map.pop(versionless, None)

    def _remove_versions_in_memory(self, tool_id: str, removed: list[str]) -> None:
        """Drop registry slots, proxies and lineage versions the index no longer offers.

        A re-indexed file can stop defining a version while the id lives on
        (an in-place version bump), and a conf change can leave a version
        indexed only as a storage-only file. Without this, an exact request for the
        old version falls through to ``_tool_versions_by_id`` and gets a proxy
        that now describes the new version. Caller must hold
        ``app._toolbox_lock``.
        """
        assert self._tool_index is not None
        slots = self._tool_versions_by_id.get(tool_id, {})
        for version in removed:
            slots.pop(version, None)
            proxy = self._cached_tools.pop((tool_id, version), None)
            # A proxy the default-entry refresh moved onto a surviving version
            # stays the panel's object; keep it reachable under that version.
            if proxy is not None and (live_version := proxy._entry.version or "") != version:
                if live_version in self._tool_index.configured_versions(tool_id):
                    self._cached_tools.setdefault((tool_id, live_version), proxy)
                    slots.setdefault(live_version, proxy)  # type: ignore[arg-type]
        with self._cache_lock:
            for key in list(self._tool_object_cache):
                if key[0] == tool_id and key[1] in removed:
                    self._tool_object_cache.pop(key, None)
        lineage = self._lineage_map.lineage_map.get(tool_id) if hasattr(self, "_lineage_map") else None
        if lineage is not None:
            still_offered = set(self._index_versions_for(tool_id))
            for version in removed:
                if version not in still_offered:
                    lineage.tool_versions.discard(version)

    def _purge_tool_object_cache(self, tool_id: str) -> None:
        """Drop every parsed-tool LRU entry for ``tool_id``."""
        with self._cache_lock:
            for key, cached in list(self._tool_object_cache.items()):
                if key[0] == tool_id or cached.id == tool_id or cached.guid == tool_id:
                    self._tool_object_cache.pop(key, None)

    # === Override has_tool to check index ===

    def has_tool(
        self,
        tool_id: str | None,
        tool_version: str | None = None,
        tool_uuid: UUID | str | None = None,
        exact: bool = False,
        user: Optional["User"] = None,
    ) -> bool:
        """Check if tool exists, using index for fast lookup.

        Honors ``tool_version`` + ``exact``: an exact request for a version
        the index doesn't configure for ``tool_id`` answers ``False``
        instead of walking lineage to another version.
        """
        if tool_uuid:
            # Answer for the tool the uuid names, not an indexed tool sharing its id.
            return super().has_tool(
                tool_id=tool_id, tool_version=tool_version, tool_uuid=tool_uuid, exact=exact, user=user
            )
        if tool_id and self._tool_index:
            entries = self._tool_index.entries_by_version.get(tool_id)
            if entries is not None:
                if tool_version is None:
                    # Raw is fine here: an id with any version has a configured view.
                    return bool(entries) or tool_id in self._tool_index.entries
                if str(tool_version) in self._tool_index.configured_versions(tool_id):
                    return True
                if exact:
                    # Exact version requested and not present — say so.
                    # Don't fall through to the parent which would walk
                    # lineage and return ``True`` for any version.
                    return False
                # Non-exact: fall through to parent for lineage walk.
            elif tool_version is None and tool_id in self._tool_index.entries:
                return True
        # Short-id alias for shed installs (see ``get_tool``'s short-id
        # fallback for the rationale).
        if tool_id and tool_id in self._shed_short_id_to_guids:
            if tool_version is None:
                return True
            # For version-specific short-id lookups, check if any guid
            # mapped to this short id has the requested version.
            if self._tool_index is not None:
                for guid in self._shed_short_id_to_guids[tool_id]:
                    versions = self._tool_index.configured_versions(guid)
                    if str(tool_version) in versions:
                        return True
            if exact:
                return False
        # Fall back to parent for edge cases
        return super().has_tool(
            tool_id=tool_id,
            tool_version=tool_version,
            exact=exact,
            user=user,
        )

    # === Index access methods ===

    @property
    def tool_index(self) -> ToolIndex | None:
        """Get the tool index."""
        return self._tool_index

    def resolve_search_hit(self, tool_id: str) -> Optional["Tool"]:
        """Return a registered search hit without materialising it."""
        if (tool := self._tools_by_id.get(tool_id)) is not None:
            return tool
        if self._shed_short_id_to_guids and tool_id in self._shed_short_id_to_guids:
            for guid in sorted(self._shed_short_id_to_guids[tool_id]):
                candidate = self._tools_by_id.get(guid)
                if candidate is not None:
                    return candidate
        return None

    def latest_search_hits(self, tool_ids: list[str]) -> list[str]:
        if self._tool_index is None:
            return tool_ids
        ordered_lineages: list[str] = []
        latest_by_lineage: dict[str, ToolIndexEntry] = {}
        for tool_id in tool_ids:
            entry = self._tool_index.entries.get(tool_id)
            if entry is None:
                continue
            lineage_id = remove_version_from_guid(entry.id) or entry.id
            current = latest_by_lineage.get(lineage_id)
            if current is None:
                ordered_lineages.append(lineage_id)
                latest_by_lineage[lineage_id] = entry
            elif self._index_entry_newer(entry, current):
                latest_by_lineage[lineage_id] = entry
        return [latest_by_lineage[lineage_id].id for lineage_id in ordered_lineages]

    # The inherited ``to_dict`` keeps filtering while serving index-backed stubs.
