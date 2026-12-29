import abc
import errno
import hashlib
import logging
import os
import string
import time
from collections import namedtuple
from collections.abc import (
    Callable,
    Iterable,
    Iterator,
    Mapping,
    Sequence,
)
from dataclasses import dataclass
from errno import ENOENT
from typing import (
    Any,
    cast,
    Literal,
    Optional,
    overload,
    Protocol,
    TYPE_CHECKING,
    TypeAlias,
    Union,
)
from urllib.parse import urlparse
from uuid import UUID

from markupsafe import escape

from galaxy.exceptions import (
    ConfigurationError,
    MessageException,
    ObjectNotFound,
    RequestParameterInvalidException,
)
from galaxy.tool_util.patches import UnreadableToolPatchError
from galaxy.util import (
    Element,
    etree,
    ExecutionTimer,
    listify,
    parse_xml,
    string_as_bool,
    unicodify,
)
from galaxy.util.bunch import Bunch
from galaxy.util.json import safe_dumps
from galaxy.util.path import StrPath
from galaxy.util.tool_version import (
    is_shed_guid,
    remove_version_from_guid,
)
from .filters import FilterFactory
from .integrated_panel import ManagesIntegratedToolPanelMixin
from .lineages import LineageMap
from .panel import (
    panel_item_types,
    ToolPanelElements,
    ToolSection,
    ToolSectionLabel,
)
from .parser import (
    ensure_tool_conf_item,
    get_toolbox_parser,
)
from .views.edam import (
    EdamPanelMode,
    EdamToolPanelView,
)
from .views.favorites import (
    MY_TOOLS_PANEL_SECTION_ID,
    MY_TOOLS_PANEL_VIEW_ID,
    MyToolsToolPanelView,
)
from .views.interface import (
    ToolBoxRegistry,
    ToolPanelView,
    ToolPanelViewModel,
    ToolPanelViewModelType,
)
from .views.static import StaticToolPanelView

if TYPE_CHECKING:
    from galaxy.managers.context import (
        ProvidesHistoryContext,
        ProvidesUserContext,
    )
    from galaxy.model import (
        DynamicTool,
        User,
        Workflow,
    )
    from galaxy.model.tool_shed_install import ToolShedRepository
    from galaxy.tools import Tool
    from galaxy.tools.cache import ToolCache
    from galaxy.webapps.base.webapp import GalaxyWebTransaction
    from galaxy.work.context import SessionRequestContext

    # both web transactions and FastAPI/agents request contexts render tool panels
    PanelViewTrans: TypeAlias = "GalaxyWebTransaction | SessionRequestContext"

log = logging.getLogger(__name__)

SHED_TOOL_CONF_XML = """<?xml version="1.0"?>
<toolbox tool_path="{shed_tools_dir}">
</toolbox>
"""

# A fake ToolShedRepository constructed from a shed tool conf
_ToolConfRepository = namedtuple(
    "_ToolConfRepository",
    (
        "tool_shed",
        "name",
        "owner",
        "installed_changeset_revision",
        "changeset_revision",
        "tool_dependencies_installed_or_in_error",
        "repository_path",
        "tool_path",
    ),
)


class ToolConfRepository(_ToolConfRepository):
    def get_tool_relative_path(self, *args, **kwargs):
        # This is a somewhat public function, used by data_manager_manual for instance
        return self.tool_path, self.repository_path


class ToolBoxRegistryImpl(ToolBoxRegistry):
    """View of ToolBox provided to ToolPanelView to reason about tools loaded."""

    def __init__(self, toolbox: "AbstractToolBox"):
        self.__toolbox = toolbox

    def has_tool(self, tool_id: str) -> bool:
        toolbox = self.__toolbox
        # tool_id could be full guid, old tool id (no toolshed and version info) or versionless guid.
        return (
            tool_id in toolbox._tools_by_id
            or tool_id in toolbox._tools_by_old_id
            or bool(toolbox._lineage_map.lineage_map.get(tool_id))
        )

    def get_tool(self, tool_id: str):
        return self.__toolbox.get_tool(tool_id)

    def get_workflow(self, id: str) -> "Workflow":
        return self.__toolbox._workflows_by_id[id]

    def add_tool_to_tool_panel_view(self, tool, tool_panel_component) -> None:
        self.__toolbox.add_tool_to_tool_panel_view(tool, tool_panel_component)


DynamicToolConfDict = dict[str, Any]
MaterializationReasonName = Literal[
    "detail",
    "dependency",
    "execution",
    "installation",
    "job_setup",
    "packaging",
    "serialization",
    "tests",
    "validation",
]


class ToolLike(Protocol):
    """Lookup metadata available without parsing a tool definition."""

    @property
    def id(self) -> str | None: ...

    @property
    def name(self) -> str: ...

    @property
    def description(self) -> str: ...

    @property
    def version(self) -> str | None: ...

    @property
    def hidden(self) -> bool: ...

    @property
    def require_login(self) -> bool: ...

    @property
    def tool_type(self) -> str: ...

    @property
    def is_workflow_compatible(self) -> bool: ...

    @property
    def old_id(self) -> str | None: ...

    @property
    def icon(self) -> Any: ...

    @property
    def xrefs(self) -> Any: ...

    @property
    def config_file(self) -> Any: ...

    @property
    def tool_shed(self) -> str | None: ...

    def allow_user_access(self, user, attempting_access: bool = True) -> bool: ...

    def get_panel_section(self) -> tuple[str, str] | tuple[None, None]: ...


class AbstractToolTagManager(metaclass=abc.ABCMeta):
    @abc.abstractmethod
    def reset_tags(self):
        """Starting to load tool panels, reset all tags."""

    @abc.abstractmethod
    def handle_tags(self, tool_id, tool_definition_source):
        """Parse out tags and persist them."""


class NullToolTagManager(AbstractToolTagManager):
    def reset_tags(self) -> None:
        return None

    def handle_tags(self, tool_id, tool_definition_source) -> None:
        return None


class ToolLoadError(Exception):
    pass


class ToolLoadConfigurationConflict(Exception):
    pass


def walk_tool_directories(directory: StrPath, recursive: bool) -> Iterator[tuple[str, list[str]]]:
    """Yield ``(directory, files)`` for ``directory`` and, when ``recursive``,
    each subdirectory - skipping hidden/private (``.``/``_`` prefixed) entries.

    ``files`` are candidate tool file paths in sorted order; filtering them
    (e.g. via ``looks_like_a_tool``) is the caller's responsibility.
    """
    files = []
    subdirs = []
    for name in sorted(os.listdir(directory)):
        if name.startswith((".", "_")):
            # Very unlikely that we want to load tools from a hidden or private folder
            continue
        child = os.path.join(str(directory), name)
        if os.path.isdir(child):
            subdirs.append(child)
        else:
            files.append(child)
    yield str(directory), files
    if recursive:
        for subdir in subdirs:
            yield from walk_tool_directories(subdir, recursive)


def resolve_tool_path(tool_path: str | None, config_filename: str, default_tool_path: StrPath | None = None) -> str:
    """Resolve a tool conf's ``tool_path`` attribute to the directory its tool
    files are relative to.

    Expands the ``${tool_conf_dir}`` template; falls back to
    ``default_tool_path`` (the toolbox's ``tool_root_dir``, i.e.
    ``config.tool_path``) when the conf doesn't set one.
    """
    if not tool_path:
        # Default to backward compatible config setting.
        return str(default_tool_path) if default_tool_path else ""
    # Allow use of ${tool_conf_dir} in toolbox config files.
    tool_conf_dir = os.path.dirname(config_filename)
    tool_path_vars = {"tool_conf_dir": tool_conf_dir}
    return string.Template(tool_path).safe_substitute(tool_path_vars)


def _expand_tool_config_filenames(config_filenames: list[str]) -> list[str]:
    """Expand configured directories into ordered XML configuration paths."""
    filenames = listify(config_filenames)
    config_directories = [filename for filename in filenames if os.path.isdir(filename)]
    expanded = [filename for filename in filenames if filename not in config_directories]
    for config_directory in config_directories:
        expanded.extend(
            os.path.join(config_directory, filename)
            for filename in sorted(os.listdir(config_directory))
            if filename.endswith(".xml")
        )
    return expanded


def _collect_panel_tool_ids(panel_items: "ToolPanelElements", ids: set[str]) -> None:
    """Gather tool ids from a rendered panel, recursing into sections.

    Reads ids off the ``tool_<id>`` panel keys rather than the tool objects,
    so a ``CachedToolBox`` stub is never materialised just to answer membership.
    """
    for key, item_type, item in panel_items.panel_items_iter():
        if item_type == panel_item_types.TOOL:
            ids.add(key[len("tool_") :])
        elif item_type == panel_item_types.SECTION:
            _collect_panel_tool_ids(item.panel_items(), ids)


@dataclass(frozen=True)
class ToolListResponse:
    """The flat tool listing as pre-serialized JSON, with an ETag for it.

    ``fragments`` are the JSON encodings of the listed tools, in order. The
    ETag is derived from their content, so every web worker computes the same
    one for the same listing and a client can revalidate against any of them.
    """

    etag: str
    fragments: Sequence[bytes]

    def body(self) -> bytes:
        return b"[" + b",".join(self.fragments) + b"]"


def _versionless_tool_id(tool: ToolLike) -> str:
    """Key all versions of a tool shed tool under one id.

    Tool shed guids end in ``/<version>``; other tool ids carry no version and
    the toolbox holds a single tool for each of them.
    """
    tool_id = tool.id
    assert tool_id
    version = tool.version
    if version and tool_id.endswith(f"/{version}"):
        return tool_id[: -len(version) - 1]
    return tool_id


class AbstractToolBox(ManagesIntegratedToolPanelMixin):
    """
    Abstract container for managing a ToolPanel - containing tools and
    workflows optionally in labelled sections.
    """

    _dynamic_tool_confs: list[DynamicToolConfDict]
    _tool_panel_views: dict[str, ToolPanelView]

    def __init__(
        self,
        config_filenames: list[str],
        tool_root_dir,
        app,
        view_sources=None,
        default_panel_view="default",
        save_integrated_tool_panel: bool = True,
        load_panel_views: bool = True,
    ) -> None:
        """
        Create a toolbox from the config files named by `config_filenames`, using
        `tool_root_dir` as the base directory for finding individual tool config files.
        """
        self.__default_panel_view = default_panel_view
        # The _dynamic_tool_confs list contains dictionaries storing
        # information about the tools defined in each shed-related
        # shed_tool_conf.xml file.
        self._dynamic_tool_confs = []
        self._tools_by_id: dict[str, Tool] = {}
        self._tools_by_uuid: dict[UUID, Tool] = {}
        # Tool lineages can contain chains of related tools with different ids
        # so each will be present once in the above dictionary. The following
        # dictionary can instead hold multiple tools with different versions.
        self._tool_versions_by_id: dict[str, dict[str | None, Tool]] = {}
        self._tools_by_old_id: dict[str, list[Tool]] = {}
        self._workflows_by_id: dict[str, Workflow] = {}
        # Cache for tool's to_dict calls specific to toolbox. Invalidated on toolbox reload
        # and whenever a single tool is reloaded/removed (see _invalidate_tool_caches).
        self._tool_to_dict_cache: dict[str, dict[str, Any]] = {}
        self._tool_to_dict_cache_admin: dict[str, dict[str, Any]] = {}
        # The same payloads serialized to JSON, with a digest of each, keyed by
        # (tool id, is admin). The flat ``GET /api/tools`` listing is assembled
        # from these without serializing the whole list on every request.
        self._tool_list_fragment_cache: dict[tuple[str, bool], tuple[bytes, bytes]] = {}
        # All versions of each tool, newest first, keyed by _versionless_tool_id (lazy, cached).
        self._versions_newest_first: dict[str, list[ToolLike]] | None = None
        # Lazily-built sets of curated/edam ids drawn from the loaded tools, used to
        # validate favorite-tag / favorite-EDAM additions in O(1) rather than walking
        # the full tool list per request.
        self._curated_tool_tags: frozenset[str] | None = None
        self._tool_edam_operations: frozenset[str] | None = None
        self._tool_edam_topics: frozenset[str] | None = None
        # In-memory dictionary that defines the layout of the tool panel.
        self._tool_panel = ToolPanelElements()
        self._index = 0
        self.data_manager_tools: dict[str, Tool] = {}
        # paths of the tools refused for an unreadable patch file
        self._refused_paths: set[str] = set()
        self._lineage_map = LineageMap(self)
        # Sets self._integrated_tool_panel and self._integrated_tool_panel_config_has_contents
        self._init_integrated_tool_panel(app.config)
        # The following refers to the tool_path config setting for backward compatibility.  The shed-related
        # (e.g., shed_tool_conf.xml) files include the tool_path attribute within the <toolbox> tag.
        self._tool_root_dir = tool_root_dir
        self.app = app
        self._tool_watcher = self.app.watchers.tool_watcher
        self._tool_config_watcher = self.app.watchers.tool_config_watcher
        self._filter_factory = FilterFactory(self)
        self._tool_tag_manager = self.tool_tag_manager()
        self._init_tools_from_configs(config_filenames)

        if self.app.name == "galaxy" and self._integrated_tool_panel_config_has_contents:
            self._load_tool_panel()

        toolbox = self

        class DefaultToolPanelView(ToolPanelView):
            def apply_view(
                self, base_tool_panel: ToolPanelElements, toolbox_registry: ToolBoxRegistry
            ) -> ToolPanelElements:
                return toolbox._tool_panel

            def to_model(self) -> ToolPanelViewModel:
                model_id = "default"
                name = "Full Tool Panel"
                description = (
                    "Galaxy's fully configured toolbox panel with all sections, tools, and configured workflows loaded."
                )
                view_type = ToolPanelViewModelType.default_type
                model_class = DefaultToolPanelView.__class__.__name__
                return ToolPanelViewModel(
                    id=model_id,
                    name=name,
                    description=description,
                    model_class=model_class,
                    view_type=view_type,
                    searchable=True,
                )

        tool_panel_views_list: list[ToolPanelView] = [
            DefaultToolPanelView(),
            MyToolsToolPanelView(),
        ]

        for edam_view in listify(self.app.config.edam_panel_views):
            mode = EdamPanelMode[edam_view]
            tool_panel_views_list.append(EdamToolPanelView(self.app.datatypes_registry.edam, mode=mode))

        if view_sources is not None:
            for definition in view_sources.get_definitions():
                tool_panel_views_list.append(StaticToolPanelView(definition))

        self._tool_panel_views = {}
        for tool_panel_view in tool_panel_views_list:
            self._tool_panel_views[tool_panel_view.to_model().id] = tool_panel_view

        if load_panel_views and self.app.name == "galaxy":
            self._load_tool_panel_views()
        if save_integrated_tool_panel:
            self._save_integrated_tool_panel()

    def _default_panel_view(self, trans: "PanelViewTrans"):
        config = self.app.config
        if hasattr(config, "config_value_for_host"):
            config_value = config.config_value_for_host("default_panel_view", trans.host)
        else:
            config_value = getattr(config, "default_panel_view", None)
        return config_value or self.__default_panel_view

    def default_panel_view(self, trans):
        """Public accessor for the default tool panel view name."""
        return self._default_panel_view(trans)

    def create_tool(self, config_file: StrPath, **kwds: Any) -> "Tool":
        raise NotImplementedError()

    def create_dynamic_tool(self, dynamic_tool: "DynamicTool") -> "Tool":
        raise NotImplementedError()

    def can_load_config_file(self, config_filename):
        return True

    def _load_workflow(self, workflow_id: str) -> "Workflow":
        raise NotImplementedError()

    def tool_tag_manager(self):
        """Build a tool tag manager according to app's configuration and return it."""
        raise NotImplementedError()

    def _load_tools_from_tool_config(self) -> bool:
        """Whether a configuration walk should load its tool entries."""
        return True

    def _load_tool_config_into_live_panel(self) -> bool:
        return not self._integrated_tool_panel_config_has_contents

    def _integrated_panel_section_is_positioned(self, key: str) -> bool:
        return key in self._integrated_tool_panel

    def _mark_integrated_panel_section_positioned(self, key: str) -> None:
        pass

    def _init_tools_from_configs(self, config_filenames: list[str]) -> None:
        """Read through all tool config files and initialize tools in each
        with init_tools_from_config below.
        """
        execution_timer = ExecutionTimer()
        self._tool_tag_manager.reset_tags()
        for config_filename in _expand_tool_config_filenames(config_filenames):
            if not self.can_load_config_file(config_filename):
                continue
            try:
                self._init_tools_from_config(config_filename)
            except etree.ParseError:
                # Occasionally we experience "Missing required parameter 'shed_tool_conf'."
                # This happens if parsing the shed_tool_conf fails, so we just sleep a second and try again.
                # TODO: figure out why this fails occasionally (try installing hundreds of tools in batch ...).
                time.sleep(1)
                try:
                    self._init_tools_from_config(config_filename)
                except Exception:
                    raise
            except Exception:
                log.exception("Error loading tools defined in config %s", config_filename)
        log.debug("Reading tools from config files finished %s", execution_timer)

    def _init_tools_from_config(self, config_filename: str) -> None:
        """
        Read the configuration file and load each tool.  The following tags are currently supported:

        .. raw:: xml

            <toolbox>
                <tool file="data_source/upload.xml"/>                 # tools outside sections
                <label text="Basic Tools" id="basic_tools" />         # labels outside sections
                <workflow id="529fd61ab1c6cc36" />                    # workflows outside sections
                <section name="Get Data" id="getext">                 # sections
                    <tool file="data_source/biomart.xml" />           # tools inside sections
                    <label text="In Section" id="in_section" />       # labels inside sections
                    <workflow id="adb5f5c93f827949" />                # workflows inside sections
                    <tool file="data_source/foo.xml" labels="beta" /> # label for a single tool
                </section>
            </toolbox>

        """
        log.info(f"Parsing the tool configuration {config_filename}")
        try:
            tool_conf_source = get_toolbox_parser(config_filename)
        except OSError as exc:
            dynamic_confs = (self.app.config.shed_tool_config_file, self.app.config.migrated_tools_config)
            if config_filename in dynamic_confs and exc.errno == errno.ENOENT:
                log.info(
                    "Shed-enabled tool configuration file does not exist, but will be created on demand: %s",
                    config_filename,
                )
                stcd = dict(
                    config_filename=config_filename,
                    tool_path=self.app.config.shed_tools_dir,
                    config_elems=[],
                    create=SHED_TOOL_CONF_XML.format(shed_tools_dir=self.app.config.shed_tools_dir),
                )
                self._dynamic_tool_confs.append(stcd)
                return
            raise
        tool_path = tool_conf_source.parse_tool_path()
        parsing_shed_tool_conf = tool_conf_source.is_shed_tool_conf()
        if parsing_shed_tool_conf:
            # Keep an in-memory list of xml elements to enable persistence of the changing tool config.
            config_elems = []
        tool_conf_type = "shed tool" if parsing_shed_tool_conf else "tool"
        log.debug("Tool path for %s configuration %s is %s", tool_conf_type, config_filename, tool_path)
        tool_path = resolve_tool_path(tool_path, config_filename, self._tool_root_dir)
        # Only load the panel_dict under certain conditions.
        load_panel_dict = self._load_tool_config_into_live_panel()
        for item in tool_conf_source.parse_items():
            index = self._index
            self._index += 1
            if parsing_shed_tool_conf:
                config_elems.append(item.elem)
            self.load_item(
                item,
                tool_path=tool_path,
                load_panel_dict=load_panel_dict,
                guid=item.get("guid"),
                index=index,
            )

        if parsing_shed_tool_conf:
            # if read_only mode, (CVMFS consumer) don't add to dynamic_confs
            if os.access(config_filename, os.W_OK):
                shed_tool_conf_dict = dict(
                    config_filename=config_filename,
                    tool_path=tool_path,
                    config_elems=config_elems,
                )
                self._dynamic_tool_confs.append(shed_tool_conf_dict)

    def _get_tool_by_uuid(self, tool_uuid: UUID) -> Union["Tool", None]:
        if tool_uuid in self._tools_by_uuid:
            return self._tools_by_uuid[tool_uuid]

        if dynamic_tool := self.app.dynamic_tool_manager.get_tool_by_uuid(tool_uuid):
            return self.load_dynamic_tool(dynamic_tool)

        return None

    def panel_views(self) -> list[ToolPanelViewModel]:
        return [v.to_model() for v in self._tool_panel_views.values()]

    def panel_view_dicts(self) -> dict[str, dict]:
        return {m.id: m.model_dump(mode="json") for m in self.panel_views()}

    def panel_has_tool(self, tool: "Tool", panel_view_id: str) -> bool:
        panel_view_rendered = self._tool_panel_view_rendered[panel_view_id]
        return panel_view_rendered.has_item_recursive(tool)

    def panel_view_tool_ids(self, panel_view_id: str) -> set[str]:
        """Ids of the tools placed in the rendered panel view ``panel_view_id``.

        The by-id counterpart of :meth:`panel_has_tool`: it reads membership
        straight off the panel keys (``tool_<id>``) without touching the tool
        objects, so the cached-toolbox search filter can scope hits to a view without
        materialising anything. Raises ``KeyError`` for an unknown view,
        matching :meth:`ToolBoxSearch.search`'s contract.
        """
        panel_view_rendered = self._tool_panel_view_rendered[panel_view_id]
        ids: set[str] = set()
        _collect_panel_tool_ids(panel_view_rendered, ids)
        return ids

    def load_dynamic_tool(self, dynamic_tool: "DynamicTool") -> Union["Tool", None]:
        if not dynamic_tool.active or not dynamic_tool.public:
            return None

        tool = self.create_dynamic_tool(dynamic_tool)
        if dynamic_tool.tool_format == "GalaxyUserTool":
            # UDTs are resolved per-request via DynamicToolManager; never cache.
            return tool
        self.register_tool(tool)
        assert isinstance(dynamic_tool.uuid, UUID)
        self._tools_by_uuid[dynamic_tool.uuid] = tool
        return tool

    def unload_dynamic_tool(self, tool_uuid: UUID, tool: "Tool") -> None:
        """Undo ``load_dynamic_tool`` for ``tool``, e.g. when the transaction that created its row rolls back."""
        if self._tools_by_uuid.get(tool_uuid) is tool:
            del self._tools_by_uuid[tool_uuid]
        tool_id = tool.id
        assert tool_id
        versions = self._tool_versions_by_id.get(tool_id, {})
        version = tool.version or None
        if versions.get(version) is tool:
            del versions[version]
        if not versions:
            self._tool_versions_by_id.pop(tool_id, None)
        if self._tools_by_id.get(tool_id) is tool:
            newest = None
            for other in versions.values():
                if newest is None or self._newer_tool(other, newest):
                    newest = other
            if newest is None:
                del self._tools_by_id[tool_id]
            else:
                self._tools_by_id[tool_id] = newest
        if tool.old_id and tool in self._tools_by_old_id.get(tool.old_id, []):
            self._tools_by_old_id[tool.old_id].remove(tool)
        self._invalidate_tool_caches(tool_id)

    def load_item(
        self,
        item,
        tool_path,
        panel_dict=None,
        integrated_panel_dict=None,
        load_panel_dict: bool = True,
        guid=None,
        index: int | None = None,
    ) -> None:
        with self.app._toolbox_lock:
            item = ensure_tool_conf_item(item)
            item_type = item.type
            if panel_dict is None:
                panel_dict = self._tool_panel
            if integrated_panel_dict is None:
                integrated_panel_dict = self._integrated_tool_panel
            if item_type == "tool" and self._load_tools_from_tool_config():
                self._load_tool_tag_set(
                    item,
                    panel_dict=panel_dict,
                    integrated_panel_dict=integrated_panel_dict,
                    tool_path=tool_path,
                    load_panel_dict=load_panel_dict,
                    guid=guid,
                    index=index,
                )
            elif item_type == "workflow":
                self._load_workflow_tag_set(
                    item,
                    panel_dict=panel_dict,
                    integrated_panel_dict=integrated_panel_dict,
                    load_panel_dict=load_panel_dict,
                    index=index,
                )
            elif item_type == "section":
                self._load_section_tag_set(
                    item,
                    tool_path=tool_path,
                    load_panel_dict=load_panel_dict,
                    index=index,
                )
            elif item_type == "label":
                self._load_label_tag_set(
                    item,
                    panel_dict=panel_dict,
                    integrated_panel_dict=integrated_panel_dict,
                    load_panel_dict=load_panel_dict,
                    index=index,
                )
            elif item_type == "tool_dir":
                self._load_tooldir_tag_set(
                    item,
                    panel_dict,
                    tool_path,
                    integrated_panel_dict,
                    load_panel_dict=load_panel_dict,
                )

    def get_shed_config_dict_by_filename(self, filename) -> DynamicToolConfDict | None:
        filename = os.path.abspath(filename)
        dynamic_tool_conf_paths = []
        for shed_config_dict in self._dynamic_tool_confs:
            dynamic_tool_conf_path = os.path.abspath(shed_config_dict["config_filename"])
            dynamic_tool_conf_paths.append(dynamic_tool_conf_path)
            if dynamic_tool_conf_path == filename:
                return shed_config_dict
        log.warning(f"'{filename}' not among installable tool config files ({', '.join(dynamic_tool_conf_paths)})")
        return None

    def update_shed_config(self, shed_conf):
        """Update the in-memory descriptions of tools and write out the changes
        to integrated tool panel unless we are just deactivating a tool (since
        that doesn't affect that file).
        """
        for index, my_shed_tool_conf in enumerate(self._dynamic_tool_confs):
            if shed_conf["config_filename"] == my_shed_tool_conf["config_filename"]:
                self._dynamic_tool_confs[index] = shed_conf
        self._save_integrated_tool_panel()

    def get_section(self, section_id, new_label=None, create_if_needed=False):
        tool_panel_section_key = str(section_id)
        if tool_panel_section_key in self._tool_panel:
            # Appending a tool to an existing section in toolbox._tool_panel
            tool_section = self._tool_panel[tool_panel_section_key]
            log.debug(f"Appending to tool panel section: {str(tool_section.name)}")
        elif new_label and self._tool_panel.get_label(new_label):
            tool_section = self._tool_panel.get_label(new_label)
            assert tool_section  # redundant with the test in the elif, but cannot use := until we drop support for Python 3.7
            tool_panel_section_key = tool_section.id
        elif create_if_needed:
            # Appending a new section to toolbox._tool_panel
            if new_label is None:
                # This might add an ugly section label to the tool panel, but, oh well...
                new_label = section_id
            section_dict = {
                "name": new_label,
                "id": section_id,
                "version": "",
            }
            self.create_section(section_dict)
            tool_section = self._tool_panel[tool_panel_section_key]
            self._save_integrated_tool_panel()
        else:
            tool_section = None
        return tool_panel_section_key, tool_section

    def create_section(self, section_dict):
        tool_section = ToolSection(section_dict)
        self._tool_panel.append_section(tool_section.id, tool_section)
        log.debug(f"Loading new tool panel section: {str(tool_section.name)}")
        return tool_section

    def get_section_for_tool(self, tool) -> tuple[str, str] | tuple[None, None]:
        tool_id = tool.id
        return self._tool_panel.get_section_for_tool_id(tool_id)

    def add_tool_to_tool_panel_view(self, tool, view_panel_component):
        self.__add_tool_to_tool_panel(tool, view_panel_component)

    def __add_tool_to_tool_panel(self, tool, panel_component, section=None):
        if section is None:
            section = isinstance(panel_component, ToolSection)
        # See if a version of this tool is already loaded into the tool panel.
        # The value of panel_component will be a ToolSection (if the value of
        # section=True) or self._tool_panel (if section=False).
        if tool.hidden:
            log.debug("Skipping tool panel addition of hidden tool: %s, version: %s", tool.id, tool.version)
            return
        tool_id = str(tool.id)
        tool = self._tools_by_id[tool_id]
        log_msg = ""
        if section:
            panel_dict = panel_component.elems
        else:
            panel_dict = panel_component

        related_tool = self._lineage_in_panel(panel_dict, tool=tool)
        if related_tool:
            if self._newer_tool(tool, related_tool):
                panel_dict.replace_tool(
                    previous_tool_id=related_tool.id,
                    new_tool_id=tool_id,
                    tool=tool,
                )
                log_msg = f"Loaded tool id: {tool.id}, version: {tool.version} into tool panel."
        else:
            inserted = False
            index = self._integrated_tool_panel.index_of_tool_id(tool_id)
            if index:
                panel_dict.insert_tool(index, tool)
                inserted = True
            if not inserted:
                # Check the tool's installed versions.
                if tool.lineage is not None:
                    versions = tool.lineage.get_versions()
                    for tool_lineage_version in versions:
                        lineage_id = tool_lineage_version.id
                        index = self._integrated_tool_panel.index_of_tool_id(lineage_id)
                        if index:
                            panel_dict.insert_tool(index, tool)
                            inserted = True
                else:
                    log.warning("Could not find lineage for tool '%s'", tool.id)
                if not inserted:
                    if (
                        tool.guid is None
                        or tool.tool_shed is None
                        or tool.repository_name is None
                        or tool.repository_owner is None
                        or tool.installed_changeset_revision is None
                    ):
                        # We have a tool that was not installed from the Tool
                        # Shed, but is also not yet defined in
                        # integrated_tool_panel.xml, so append it to the tool
                        # panel.
                        panel_dict.append_tool(tool)
                        log_msg = f"Loaded tool id: {tool.id}, version: {tool.version} into tool panel.."
                    else:
                        # We are in the process of installing the tool or we are reloading the whole toolbox.
                        tool_lineage = self._lineage_map.get(tool_id)
                        already_loaded = self._lineage_in_panel(panel_dict, tool_lineage=tool_lineage) is not None
                        if not already_loaded:
                            # If the tool is not defined in integrated_tool_panel.xml, append it to the tool panel.
                            panel_dict.append_tool(tool)
                            log_msg = f"Loaded tool id: {tool.id}, version: {tool.version} into tool panel...."
        if log_msg and (not hasattr(self.app, "tool_cache") or tool_id in self.app.tool_cache._new_tool_ids):
            log.debug(log_msg)

    def _load_tool_panel_views(self) -> None:
        self._tool_panel_view_rendered: dict[str, ToolPanelElements] = {}
        registry = ToolBoxRegistryImpl(self)
        for key, view in self._tool_panel_views.items():
            self._tool_panel_view_rendered[key] = view.apply_view(self._integrated_tool_panel, registry)

    def _load_tool_panel(self):
        execution_timer = ExecutionTimer()
        self._integrated_tool_panel.remove_unresolved_tools()
        for key, item_type, val in self._integrated_tool_panel.panel_items_iter():
            if item_type == panel_item_types.TOOL:
                tool_id = key.replace("tool_", "", 1)
                if val is not None and tool_id in self._tools_by_id:
                    self.__add_tool_to_tool_panel(val, self._tool_panel, section=False)
                    self._tool_panel.record_section_for_tool_id(tool_id, "", "")
            elif item_type == panel_item_types.WORKFLOW:
                workflow_id = key.replace("workflow_", "", 1)
                if workflow_id in self._workflows_by_id:
                    workflow = self._workflows_by_id[workflow_id]
                    self._tool_panel[key] = workflow
                    log.debug(f"Loaded workflow: {workflow_id} {workflow.name}")
            elif item_type == panel_item_types.LABEL:
                self._tool_panel[key] = val
            elif item_type == panel_item_types.SECTION:
                section_dict = {
                    "id": val.id or "",
                    "name": val.name or "",
                    "version": val.version or "",
                }
                section = ToolSection(section_dict)
                log.debug(f"Loading section: {section_dict.get('name')}")
                for section_key, section_item_type, section_val in val.panel_items_iter():
                    if section_item_type == panel_item_types.TOOL:
                        tool_id = section_key.replace("tool_", "", 1)
                        if section_val is not None and tool_id in self._tools_by_id:
                            self.__add_tool_to_tool_panel(section_val, section, section=True)
                            self._tool_panel.record_section_for_tool_id(tool_id, key, val.name)
                    elif section_item_type == panel_item_types.WORKFLOW:
                        workflow_id = section_key.replace("workflow_", "", 1)
                        if workflow_id in self._workflows_by_id:
                            workflow = self._workflows_by_id[workflow_id]
                            section.elems[section_key] = workflow
                            log.debug(f"Loaded workflow: {workflow_id} {workflow.name}")
                    elif section_item_type == panel_item_types.LABEL:
                        if section_val:
                            section.elems[section_key] = section_val
                            log.debug(f"Loaded label: {section_val.text}")
                self._tool_panel[key] = section
        log.debug("Loading tool panel finished %s", execution_timer)

    def _load_integrated_tool_panel_keys(self):
        """
        Load the integrated tool panel keys, setting values for tools and
        workflows to None.  The values will be reset when the various tool
        panel config files are parsed, at which time the tools and workflows
        are loaded.
        """
        tree = parse_xml(self._integrated_tool_panel_config)
        root = tree.getroot()
        for elem in root:
            key = elem.get("id")
            if elem.tag == "tool":
                self._integrated_tool_panel.stub_tool(key)
            elif elem.tag == "workflow":
                self._integrated_tool_panel.stub_workflow(key)
            elif elem.tag == "section":
                section = ToolSection(elem)
                for section_elem in elem:
                    section_id = section_elem.get("id")
                    assert (
                        section_id
                    ), f"Element '{etree.tostring(section_elem, encoding='unicode')}' did not specify 'id' attribute"
                    if section_elem.tag == "tool":
                        section.elems.stub_tool(section_id)
                    elif section_elem.tag == "workflow":
                        section.elems.stub_workflow(section_id)
                    elif section_elem.tag == "label":
                        section.elems.stub_label(section_id)
                self._integrated_tool_panel.append_section(key, section)
            elif elem.tag == "label":
                self._integrated_tool_panel.stub_label(key)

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
        """Attempt to locate a tool in the tool box. Note that `exact` only refers to the `tool_id`, not the `tool_version`."""
        if tool_id is None and tool_uuid is None:
            raise RequestParameterInvalidException("get_tool cannot be called with both tool_id and tool_uuid as None")
        elif tool_uuid:
            if user:
                unprivileged_tool = self.get_unprivileged_tool_or_none(user, tool_uuid=tool_uuid)
                if unprivileged_tool:
                    return unprivileged_tool
            tool_uuid = tool_uuid if isinstance(tool_uuid, UUID) else UUID(tool_uuid)
            tool_from_uuid = self._get_tool_by_uuid(tool_uuid)
            if tool_from_uuid is None:
                raise ObjectNotFound(f"Failed to find a tool with uuid [{tool_uuid}]")
            return tool_from_uuid
        assert tool_id

        if tool_version:
            tool_version = str(tool_version)

        if get_all_versions and exact:
            raise RequestParameterInvalidException(
                "get_tool cannot be called with both get_all_versions and exact as True"
            )

        if is_shed_guid(tool_id):  # test if tool came from a toolshed
            tool_id_without_tool_shed = tool_id.split("/repos/")[1]
            available_tool_sheds_parsed = [urlparse(_) for _ in self.app.tool_shed_registry.tool_sheds.values()]
            available_tool_sheds = [
                url.geturl().replace(f"{url.scheme}://", "", 1) for url in available_tool_sheds_parsed
            ]
            tool_ids = [f"{tool_shed}repos/{tool_id_without_tool_shed}" for tool_shed in available_tool_sheds]
            if tool_id in tool_ids:  # move original tool_id to the top of tool_ids
                tool_ids.remove(tool_id)
            tool_ids.insert(0, tool_id)
        else:
            tool_ids = [tool_id]
        for tool_id in tool_ids:
            if tool_id in self._tools_by_id and not get_all_versions:
                # tool_id exactly matches an available tool by id (which is 'old' tool_id or guid)
                if not tool_version:
                    return self._tools_by_id[tool_id]
                elif tool_version in self._tool_versions_by_id[tool_id]:
                    return self._tool_versions_by_id[tool_id][tool_version]
            # should be if exact=True not elif? Otherwise we can end up doing non-exact searches even
            # if exact=True. Anyway, changing it breaks a lot of tests involving built-in tools
            elif exact:
                # We're looking for an exact match, so we skip lineage and
                # versionless mapping, though we may want to check duplicate
                # toolsheds
                continue
            # exact tool id match not found, or all versions requested, search for other options, e.g. migrated tools or different versions
            rval = []
            tool_lineage = self._lineage_map.get(tool_id)
            if tool_lineage:
                lineage_tool_versions = tool_lineage.get_versions()
                for lineage_tool_version in lineage_tool_versions:
                    lineage_tool = self._tool_from_lineage_version(lineage_tool_version)
                    if lineage_tool:
                        rval.append(lineage_tool)
            if not rval:
                # still no tool, do a deeper search and try to match by old ids
                if tool_id in self._tools_by_old_id:
                    rval.extend(self._tools_by_old_id[tool_id])
                if get_all_versions and tool_id in self._tool_versions_by_id:
                    for tool in self._tool_versions_by_id[tool_id].values():
                        if tool not in rval:
                            rval.append(tool)

                # if we don't have a lineage_map for this tool we need to sort by version,
                # so that the last tool in rval is the newest tool.
                rval.sort(key=lambda t: t.version_object)
            if rval:
                if get_all_versions:
                    return rval
                else:
                    if tool_version:
                        # return first tool with matching version
                        for tool in rval:
                            if tool.version == tool_version:
                                return tool
                    # No tool matches by version, simply return the newest matching tool
                    return rval[-1]
            # We now likely have a Toolshed guid passed in, but no supporting database entries
            # If the tool exists by exact id and is loaded then provide exact match within a list
            if tool_id in self._tools_by_id:
                if get_all_versions:
                    return [self._tools_by_id[tool_id]]
                else:
                    return self._tools_by_id[tool_id]
        return None

    def has_tool(
        self,
        tool_id: str | None,
        tool_version: str | None = None,
        tool_uuid: UUID | str | None = None,
        exact: bool = False,
        user: Optional["User"] = None,
    ):
        return (
            self.get_tool(tool_id, tool_version=tool_version, tool_uuid=tool_uuid, exact=exact, user=user) is not None
        )

    def get_tool_at_version(self, tool_id: str, tool_version: str) -> ToolLike | None:
        """Resolve the tool ``tool_id`` names, only at ``tool_version``.

        ``tool_id`` may be the tool's id, its short (old) id or, for a Tool Shed
        tool, its versionless guid. A versioned guid names only its own version.
        """
        tool_version = str(tool_version)
        # Try the exact id first: a non-exact lookup of a short id shared by
        # several repositories may settle on another repository's version.
        for exact in (True, False):
            tool = self.get_tool(tool_id, tool_version=tool_version, exact=exact)
            if tool is not None and tool.version == tool_version and _tool_id_names_tool(tool_id, tool):
                return tool
        return None

    def get_unprivileged_tool(self, user: "User", tool_uuid: UUID | str) -> Optional["Tool"]:
        return None

    def get_unprivileged_tool_or_none(self, user: "User", tool_uuid: UUID | str) -> Optional["Tool"]:
        return None

    def is_missing_shed_tool(self, tool_id: str) -> bool:
        """Confirm that the tool ID does reference a shed tool and is not installed."""
        if "repos" not in tool_id:
            # This is not a shed tool.
            return False
        # This is a valid tool, and it is from a toolshed. Check if it's
        # missing from the toolbox.
        if tool_id not in self._tools_by_id:
            return True
        return False

    def get_loaded_tools_by_lineage(self, tool_id: str) -> list:
        """Get all loaded tools associated by lineage to the tool whose id is tool_id."""
        if tool_lineage := self._lineage_map.get(tool_id):
            lineage_tool_versions = tool_lineage.get_versions()
            available_tool_versions = []
            for lineage_tool_version in lineage_tool_versions:
                tool = self._tool_from_lineage_version(lineage_tool_version)
                if tool:
                    available_tool_versions.append(tool)
            return available_tool_versions
        else:
            if tool_id in self._tools_by_id:
                tool = self._tools_by_id[tool_id]
                return [tool]
        return []

    def invalidate_index_cache(self) -> None:
        """Drop any cached tool-index state.

        No-op for the eager toolbox — there is no external index to go
        stale. ``CachedToolBox`` overrides this to re-read the persistent
        ``ToolIndex`` after an out-of-band populator write.
        """

    def tools(self):
        # Snapshot the id list so a concurrent shed install can't mutate
        # the dict mid-iteration.
        for tool_id in list(self._tools_by_id):
            tool = self._tools_by_id.get(tool_id)
            if tool is not None:
                yield tool_id, tool

    def dynamic_confs(self, include_migrated_tool_conf=False) -> list[DynamicToolConfDict]:
        confs = []
        for dynamic_tool_conf_dict in self._dynamic_tool_confs:
            dynamic_tool_conf_filename = dynamic_tool_conf_dict["config_filename"]
            if include_migrated_tool_conf or (dynamic_tool_conf_filename != self.app.config.migrated_tools_config):
                confs.append(dynamic_tool_conf_dict)
        return confs

    def default_shed_tool_conf_dict(self) -> DynamicToolConfDict:
        """If set, returns the first shed_tool_conf_dict corresponding to shed_tool_config_file, else the first dynamic conf."""
        dynamic_confs = self.dynamic_confs(include_migrated_tool_conf=False)
        # Pick the first tool config that doesn't set `is_shed_conf="false"` and that is not a migrated_tool_conf
        try:
            shed_config_dict = dynamic_confs[0]
        except IndexError:
            raise ConfigurationError("No shed_tool_conf file active")
        if self.app.config.shed_tool_config_file in self.app.config.tool_configs:
            # Use shed_tool_config_file if loaded
            for shed_config_dict in dynamic_confs:
                if shed_config_dict.get("config_filename") == self.app.config.shed_tool_config_file:
                    break
        return shed_config_dict

    def dynamic_conf_filenames(self):
        """Return list of dynamic tool configuration filenames (shed_tools).
        These must be used with various dynamic tool configuration update
        operations (e.g. with update_shed_config).
        """
        for dynamic_tool_conf_dict in self.dynamic_confs():
            yield dynamic_tool_conf_dict["config_filename"]

    def _path_template_kwds(self):
        return {}

    def _load_tool_tag_set(
        self,
        item,
        panel_dict,
        integrated_panel_dict,
        tool_path,
        load_panel_dict: bool,
        guid=None,
        index: int | None = None,
    ) -> None:
        try:
            path_template = item.get("file")
            template_kwds = self._path_template_kwds()
            path = string.Template(path_template).safe_substitute(**template_kwds)
            concrete_path = os.path.join(tool_path, path)
            if not self._tool_file_on_disk(concrete_path):
                # This is a lot faster than attempting to load a non-existing tool
                raise OSError(ENOENT, os.strerror(ENOENT))
            tool_shed_repository = None
            can_load_into_panel_dict = True

            tool = self.load_tool_from_cache(concrete_path)
            from_cache = tool is not None
            if tool and guid and tool.id != guid:
                # In rare cases a tool shed tool is loaded into the cache without guid.
                # In that case recreating the tool will correct the cached version.
                from_cache = False
            if guid and not from_cache:  # tool was not in cache and is a tool shed tool
                tool_shed_repository = self.get_tool_repository_from_xml_item(item.elem, concrete_path)
                if tool_shed_repository:
                    if not isinstance(tool_shed_repository, ToolConfRepository):
                        # The shed tool is in the install database
                        # Only load tools if the repository is not deactivated or uninstalled.
                        can_load_into_panel_dict = not tool_shed_repository.deleted
                    tool = self.load_tool(
                        concrete_path,
                        guid=guid,
                        tool_shed_repository=tool_shed_repository,
                        use_cached=False,
                    )
            if not tool:  # tool was not in cache and is not a tool shed tool.
                tool = self.load_tool(concrete_path, use_cached=False)
            if string_as_bool(item.get("hidden", False)):
                tool.hidden = True
            key = f"tool_{str(tool.id)}"
            if can_load_into_panel_dict:
                if guid and not from_cache:
                    assert (
                        tool_shed_repository is not None
                    )  # tell type system if can_load_into_panel_dict, this can't be none
                    tool.tool_shed = tool_shed_repository.tool_shed
                    tool.repository_name = tool_shed_repository.name
                    tool.repository_owner = tool_shed_repository.owner
                    tool.installed_changeset_revision = tool_shed_repository.installed_changeset_revision
                    tool.guid = guid
                    tool.version = item.elem.find("version").text
                if item.has_elem:
                    self._tool_tag_manager.handle_tags(tool.id, item.elem)
                self.__add_tool(tool, load_panel_dict, panel_dict)
            # Always load the tool into the integrated_panel_dict, or it will not be included in the integrated_tool_panel.xml file.
            integrated_panel_dict.update_or_append(index, key, tool)
            # If labels were specified in the toolbox config, attach them to
            # the tool.
            labels = item.labels
            if labels is not None:
                tool.labels = labels
        except OSError as exc:
            exc_info = exc.errno != ENOENT
            log.error("Error reading tool configuration file from path '%s': %s", path, exc, exc_info=exc_info)
        except UnreadableToolPatchError as exc:
            # no need for a stack trace, the message says which file to fix
            log.error("%s", exc)
        except Exception:
            log.exception("Error reading tool from path: %s", path)

    def _tool_file_on_disk(self, path: str) -> bool:
        """Existence gate for a conf-referenced tool file.

        A per-tool stat dominates the walk of a large shed conf on a
        network filesystem (CVMFS); the cached toolbox overrides this to
        answer from its index instead.
        """
        return os.path.exists(path)

    def _missing_repository_log_level(self, path: str) -> int:
        """Severity for a shed tool whose repository has no install-DB row.

        Warning by default — for the eager toolbox that usually means lost
        install records. The cached toolbox downgrades index-covered tools:
        conf-provided repositories (a CVMFS shed conf) are absent from the
        install database by design, and one warning per tool is thousands
        of lines per boot there.
        """
        return logging.WARNING

    def get_tool_repository_from_xml_item(
        self, elem: Element, path: str
    ) -> Union[ToolConfRepository, "ToolShedRepository"]:
        tool_shed_el = elem.find("tool_shed")
        assert tool_shed_el is not None
        tool_shed = tool_shed_el.text
        assert tool_shed
        repository_name_el = elem.find("repository_name")
        assert repository_name_el is not None
        repository_name = repository_name_el.text
        assert repository_name
        repository_owner_el = elem.find("repository_owner")
        assert repository_owner_el is not None
        repository_owner = repository_owner_el.text
        assert repository_owner
        # The definition of `installed_changeset_revision` for a repository is that it has been cloned at <tool_path/toolshed/repos/owner/name/installed_changeset_revision>
        # so if we load a tool it needs to be at a path that contains `installed_changeset_revision`.
        path_to_installed_changeset_revision = os.path.join(tool_shed, "repos", repository_owner, repository_name)
        if path_to_installed_changeset_revision in path:
            installed_changeset_revision: str | None = path[
                path.index(path_to_installed_changeset_revision) + len(path_to_installed_changeset_revision) :
            ].split(os.path.sep)[1]
        else:
            installed_changeset_revision_elem = elem.find("installed_changeset_revision")
            if installed_changeset_revision_elem is None:
                # Backward compatibility issue - the tag used to be named 'changeset_revision'.
                installed_changeset_revision_elem = elem.find("changeset_revision")
                assert installed_changeset_revision_elem is not None
            installed_changeset_revision = installed_changeset_revision_elem.text
        repository: ToolConfRepository | ToolShedRepository = self._get_tool_shed_repository(
            tool_shed=tool_shed,
            name=repository_name,
            owner=repository_owner,
            installed_changeset_revision=installed_changeset_revision,
        )
        if not repository:
            msg = (
                "Attempted to load tool shed tool, but the repository with name '%s' from owner '%s' was not found "
                "in database. Tool will be loaded without install database."
            )
            log.log(self._missing_repository_log_level(path), msg, repository_name, repository_owner)
            # Figure out path to repository on disk given the tool shed info and the path to the tool contained in the repo
            assert installed_changeset_revision
            repository_path = os.path.join(
                tool_shed, "repos", repository_owner, repository_name, installed_changeset_revision
            )
            tool_path = path[: path.index(repository_path)]
            repository = ToolConfRepository(
                tool_shed,
                repository_name,
                repository_owner,
                installed_changeset_revision,
                installed_changeset_revision,
                None,
                repository_path,
                tool_path,
            )
            tsr_cache = self.app.tool_shed_repository_cache
            if tsr_cache:
                tsr_cache.add_local_repository(repository)
        return repository

    @abc.abstractmethod
    def _get_tool_shed_repository(
        self, tool_shed: str, name: str, owner: str, installed_changeset_revision: str | None
    ) -> "ToolShedRepository":
        # Abstract class doesn't have a dependency on the database, for full Tool Shed
        # support the actual Galaxy ToolBox implements this method and returns a Tool Shed repository.
        ...

    def __add_tool(self, tool: "Tool", load_panel_dict: bool, panel_dict) -> None:
        # Allow for the same tool to be loaded into multiple places in the
        # tool panel.  We have to handle the case where the tool is contained
        # in a repository installed from the tool shed, and the Galaxy
        # administrator has retrieved updates to the installed repository.  In
        # this case, the tool may have been updated, but the version was not
        # changed, so the tool should always be reloaded here.  We used to
        # only load the tool if it was not found in self._tools_by_id, but
        # performing that check did not enable this scenario.
        tool._lineage = self._lineage_map.register(tool)
        self.register_tool(tool)
        if load_panel_dict:
            self.__add_tool_to_tool_panel(tool, panel_dict)

    def _load_workflow_tag_set(
        self, item, panel_dict, integrated_panel_dict, load_panel_dict: bool, index: int | None = None
    ) -> None:
        try:
            # TODO: should id be encoded?
            workflow_id = item.get("id")
            workflow = self._load_workflow(workflow_id)
            self._workflows_by_id[workflow_id] = workflow
            key = f"workflow_{workflow_id}"
            if load_panel_dict:
                panel_dict[key] = workflow
            # Always load workflows into the integrated_panel_dict.
            integrated_panel_dict.update_or_append(index, key, workflow)
        except Exception:
            log.exception("Error loading workflow: %s", workflow_id)

    def _load_label_tag_set(
        self, item, panel_dict, integrated_panel_dict, load_panel_dict: bool, index: int | None = None
    ) -> None:
        label = ToolSectionLabel(item)
        key = f"label_{label.id}"
        if load_panel_dict:
            panel_dict[key] = label
        integrated_panel_dict.update_or_append(index, key, label)

    def _load_section_tag_set(self, item, tool_path, load_panel_dict: bool, index: int | None = None) -> None:
        key = item.get("id")
        assert key is not None
        if key in self._tool_panel:
            section = self._tool_panel[key]
            elems = section.elems
        else:
            section = ToolSection(item)
            elems = section.elems
        positioned = self._integrated_panel_section_is_positioned(key)
        existing_integrated_section = self._integrated_tool_panel.get(key)
        if positioned and isinstance(existing_integrated_section, ToolSection):
            integrated_section = existing_integrated_section
        else:
            integrated_section = ToolSection(item)
            if isinstance(existing_integrated_section, ToolSection):
                integrated_section.elems.update(existing_integrated_section.elems)
        integrated_elems = integrated_section.elems
        for sub_index, sub_item in enumerate(item.items):
            self.load_item(
                sub_item,
                tool_path=tool_path,
                panel_dict=elems,
                integrated_panel_dict=integrated_elems,
                load_panel_dict=load_panel_dict,
                guid=sub_item.get("guid"),
                index=sub_index,
            )

        # Ensure each tool's section is stored
        for section_key, section_item_type, section_item in integrated_elems.panel_items_iter():
            if section_item_type == panel_item_types.TOOL:
                if section_item:
                    tool_id = section_key.replace("tool_", "", 1)
                    self._tool_panel.record_section_for_tool_id(tool_id, integrated_section.id, integrated_section.name)

        if load_panel_dict:
            self._tool_panel[key] = section
        # Always load sections into the integrated_tool_panel.
        if key in self._integrated_tool_panel and not positioned:
            del self._integrated_tool_panel[key]
        self._integrated_tool_panel.update_or_append(index, key, integrated_section)
        self._mark_integrated_panel_section_positioned(key)

    def _load_tooldir_tag_set(self, item, elems, tool_path, integrated_elems, load_panel_dict: bool) -> None:
        directory = os.path.join(tool_path, item.get("dir"))
        recursive = string_as_bool(item.get("recursive", True))
        self._watch_directory(
            directory,
            elems,
            integrated_elems,
            load_panel_dict,
            recursive,
            force_watch=True,
            load_existing=self._load_tools_from_tool_config(),
        )

    def _watch_directory(
        self,
        directory: StrPath,
        elems: ToolPanelElements,
        integrated_elems: ToolPanelElements,
        load_panel_dict: bool,
        recursive: bool,
        force_watch: bool = False,
        load_existing: bool = True,
    ) -> None:
        def quick_load(tool_file: StrPath, async_load: bool = True) -> str | None:
            if not self._looks_like_a_tool(str(tool_file)):
                return None
            try:
                tool = self.load_tool(tool_file)
                self.__add_tool(tool, load_panel_dict, elems)
                # Always load the tool into the integrated_panel_dict, or it will not be included in the integrated_tool_panel.xml file.
                key = f"tool_{str(tool.id)}"
                integrated_elems[key] = tool

                if async_load:
                    self._load_tool_panel()
                    self._load_tool_panel_views()
                    self._save_integrated_tool_panel()
                return tool.id
            except ToolLoadConfigurationConflict as e:
                log.warning(f"Configuration does not permit loading tool {tool_file} - {e}")
            except (ToolLoadError, UnreadableToolPatchError) as e:
                # no need for full stack trace - ToolLoadError corresponds to a known load
                # error with defined cause that is included in the message
                log.error(f"Failed to load potential tool {tool_file} - {e}")
            except Exception:
                log.exception("Failed to load potential tool %s.", tool_file)
            return None

        if not os.path.isdir(directory):
            log.error("Failed to read tool directory %s.", directory)
            return
        for dirpath, files in walk_tool_directories(directory, recursive):
            tool_loaded = False
            for child_path in files:
                if self._looks_like_a_tool(child_path):
                    if load_existing:
                        tool_loaded = bool(quick_load(child_path, async_load=False)) or tool_loaded
                    else:
                        tool_loaded = True
            if (tool_loaded or (force_watch and dirpath == str(directory))) and self._tool_watcher:
                self._tool_watcher.watch_directory(dirpath, quick_load)

    def load_tool_for_config(self, config_file: StrPath, guid: str) -> "Tool":
        """Load a Tool Shed tool only to write its entry in Galaxy's config files, without registering or caching it.

        This works for a tool that Galaxy refuses to load for an unreadable patch file, so its entry is there when the
        file can be read. Never run the returned tool: it may be unpatched. Its code files aren't run either.
        """
        return self.create_tool(config_file, guid=guid, apply_patches=False, allow_code_files=False)

    def load_tool(
        self,
        config_file: StrPath,
        guid: str | None = None,
        tool_shed_repository: "ToolConfRepository | ToolShedRepository | None" = None,
        use_cached: bool = False,
        **kwds: Any,
    ) -> "Tool":
        """Load a single tool from the file named by `config_file` and return an instance of `Tool`."""
        # Parse XML configuration file and get the root element
        tool: Tool | None = None
        if use_cached:
            tool = self.load_tool_from_cache(config_file)
        if not tool or guid and guid != tool.guid:
            try:
                tool = self.create_tool(
                    config_file,
                    tool_shed_repository=tool_shed_repository,
                    guid=guid,
                    **kwds,
                )
            except UnreadableToolPatchError:
                # A copy loaded earlier lacks the patch, or the tool's files changed since it was read. Drop it rather
                # than recover it.
                self._remove_tools_loaded_from(config_file)
                raise
            except Exception:
                # If the tool is broken but still exists we can load it from the cache
                tool = self.load_tool_from_cache(config_file, recover_tool=True)
                if tool:
                    log.exception(f"Tool '{config_file}' is not valid:")
                    tool.tool_errors = "Current on-disk tool is not valid"
                else:
                    raise
            if tool.tool_shed_repository or not guid:
                self.add_tool_to_cache(tool, config_file)
            self.watch_tool(tool)
        return tool

    def watch_tool(self, tool):
        if not tool.id.startswith("__"):
            # do not monitor special tools written to tmp directory - no reason
            # to monitor such a large directory.
            if self._tool_config_watcher:
                [self._tool_config_watcher.watch_file(macro_path) for macro_path in tool._macro_paths]

    def add_tool_to_cache(self, tool: "Tool", config_file: StrPath) -> None:
        tool_cache: ToolCache | None = getattr(self.app, "tool_cache", None)
        if tool_cache:
            tool_cache.cache_tool(config_file, tool)

    def load_tool_from_cache(self, config_file: StrPath, recover_tool: bool = False) -> Union["Tool", None]:
        tool_cache: ToolCache | None = getattr(self.app, "tool_cache", None)
        tool = None
        if tool_cache:
            if recover_tool:
                tool = tool_cache.get_removed_tool(config_file)
            else:
                tool = tool_cache.get_tool(config_file)
        return tool

    def load_hidden_lib_tool(self, path):
        tool_xml = os.path.join(os.getcwd(), "lib", path)
        return self.load_hidden_tool(tool_xml)

    def load_hidden_tool(self, config_file, **kwds):
        """Load a hidden tool (in this context meaning one that does not
        appear in the tool panel) and register it in _tools_by_id.
        """
        tool = self.load_tool(config_file, **kwds)
        self.register_tool(tool)
        return tool

    def register_tool(self, tool: "Tool") -> None:
        tool_id = tool.id
        assert tool_id
        version = tool.version or None
        if tool_id not in self._tool_versions_by_id:
            self._tool_versions_by_id[tool_id] = {version: tool}
        else:
            self._tool_versions_by_id[tool_id][version] = tool
        if tool_id in self._tools_by_id:
            related_tool = self._tools_by_id[tool_id]
            # This one becomes the default un-versioned tool
            # if newer.
            if self._newer_tool(tool, related_tool):
                self._tools_by_id[tool_id] = tool
        else:
            self._tools_by_id[tool_id] = tool
        # Always drop stale caches: callers re-register on reload (same id, new
        # object) and may also mutate `tool_tags` / `edam_*` on the existing
        # tool before re-registering. Invalidating unconditionally keeps the
        # to_dict + curated-id-set caches consistent with the live tool.
        self._invalidate_tool_caches(tool_id)
        if old_id := tool.old_id:
            if old_id not in self._tools_by_old_id:
                self._tools_by_old_id[old_id] = []
            if tool not in self._tools_by_old_id[old_id]:
                self._tools_by_old_id[old_id].append(tool)

    def _invalidate_tool_caches(self, tool_id: str | None = None) -> None:
        """Drop cached `to_dict` payloads and curated/EDAM id sets.

        Called whenever a tool is registered, reloaded, or removed so callers don't
        observe stale `tool_tags` / `edam_*` data through the toolbox payload caches.
        """
        if tool_id is None:
            self._tool_to_dict_cache.clear()
            self._tool_to_dict_cache_admin.clear()
            self._tool_list_fragment_cache.clear()
        else:
            self._tool_to_dict_cache.pop(tool_id, None)
            self._tool_to_dict_cache_admin.pop(tool_id, None)
            self._tool_list_fragment_cache.pop((tool_id, False), None)
            self._tool_list_fragment_cache.pop((tool_id, True), None)
        # Adding, reloading or removing a tool changes the versions a tool has.
        self._versions_newest_first = None
        self._curated_tool_tags = None
        self._tool_edam_operations = None
        self._tool_edam_topics = None

    def _collect_tool_attribute_set(self, attribute: str) -> frozenset[str]:
        values: set = set()
        for _, tool in self.tools():
            attr_values = getattr(tool, attribute, None) or ()
            values.update(value for value in attr_values if isinstance(value, str) and value)
        return frozenset(values)

    @property
    def curated_tool_tags(self) -> frozenset[str]:
        """Set of curated tag names known to the loaded tools (lazy, cached)."""
        if self._curated_tool_tags is None:
            self._curated_tool_tags = self._collect_tool_attribute_set("tool_tags")
        return self._curated_tool_tags

    def curated_tool_tags_by_id(self, trans: "ProvidesUserContext") -> dict[str, list[str]]:
        """Map the ids of tools visible to the user to their curated tags."""
        filter_method = self._build_filter_method(trans)
        mapping: dict[str, list[str]] = {}
        for _, tool in self.tools():
            if tool.tool_tags and filter_method(tool, panel_item_types.TOOL):
                mapping[tool.id] = list(tool.tool_tags)
        return mapping

    @property
    def tool_edam_operations(self) -> frozenset[str]:
        """Set of EDAM operation ids referenced by loaded tools (lazy, cached)."""
        if self._tool_edam_operations is None:
            self._tool_edam_operations = self._collect_tool_attribute_set("edam_operations")
        return self._tool_edam_operations

    @property
    def tool_edam_topics(self) -> frozenset[str]:
        """Set of EDAM topic ids referenced by loaded tools (lazy, cached)."""
        if self._tool_edam_topics is None:
            self._tool_edam_topics = self._collect_tool_attribute_set("edam_topics")
        return self._tool_edam_topics

    def package_tool(self, trans: "GalaxyWebTransaction", tool_id):
        """
        Create a tarball with the tool's xml, help images, and test data.
        :param trans: the web transaction
        :param tool_id: the tool ID from app.toolbox
        :returns: tuple of tarball filename, success True/False, message/None
        """
        # Make sure the tool is actually loaded.
        if tool_id not in self._tools_by_id:
            raise ObjectNotFound(f"No tool found with id '{escape(tool_id)}'.")
        else:
            tool = self._tools_by_id[tool_id]
            return self.materialize_tool(tool, reason="packaging").to_archive()

    def reload_tool_by_id(self, tool_id: str) -> tuple[str | dict[str, str], str]:
        """
        Attempt to reload the tool identified by 'tool_id', if successful
        replace the old tool.
        """
        message: str | dict[str, str]
        if tool_id not in self._tools_by_id:
            message = f"No tool with id '{escape(tool_id)}'."
            status = "error"
        else:
            old_tool = self._tools_by_id[tool_id]
            assert old_tool.config_file
            try:
                new_tool = self.load_tool(
                    old_tool.config_file,
                    guid=old_tool.guid,
                    tool_shed_repository=old_tool.tool_shed_repository,
                    use_cached=False,
                )
            except UnreadableToolPatchError as e:
                log.error("%s", e)
                return str(e), "error"
            # The tool may have been installed from a tool shed, so set the tool shed attributes.
            # Since the tool version may have changed, we don't override it here.
            new_tool.id = old_tool.id
            new_tool.guid = old_tool.guid
            new_tool.tool_shed = old_tool.tool_shed
            new_tool.repository_name = old_tool.repository_name
            new_tool.repository_owner = old_tool.repository_owner
            new_tool.installed_changeset_revision = old_tool.installed_changeset_revision
            new_tool.old_id = old_tool.old_id
            # Replace old_tool with new_tool in self._tool_panel
            self._tool_panel.replace_tool_for_id(tool_id, new_tool)
            # (Re-)Register the reloaded tool, this will handle
            #  _tools_by_id and _tool_versions_by_id
            self.register_tool(new_tool)
            assert old_tool.id
            message = {"name": old_tool.name, "id": old_tool.id, "version": old_tool.version}
            status = "done"
        return message, status

    def _remove_tools_loaded_from(self, config_file: StrPath) -> None:
        """Drop every registered or cached copy of the tool in ``config_file``, however it can be looked up."""
        # The cached toolbox's stubs hold the path as configured.
        self._refused_paths.update((os.path.realpath(config_file), os.path.abspath(config_file)))
        from_path = self._loaded_from(config_file)
        for tool_id, versions in list(self._tool_versions_by_id.items()):
            kept = {version: tool for version, tool in versions.items() if not from_path(tool)}
            if kept:
                self._tool_versions_by_id[tool_id] = kept
            else:
                del self._tool_versions_by_id[tool_id]
        for tool_id, tool in list(self._tools_by_id.items()):
            if from_path(tool):
                if others := self._tool_versions_by_id.get(tool_id):
                    self._tools_by_id[tool_id] = newest = max(others.values(), key=lambda t: t.version_object)
                    self._tool_panel.replace_tool_for_id(tool_id, newest)
                else:
                    del self._tools_by_id[tool_id]
                    self._tool_panel.remove_tool(tool_id)
        for old_id, tools in list(self._tools_by_old_id.items()):
            if others_by_old_id := [tool for tool in tools if not from_path(tool)]:
                self._tools_by_old_id[old_id] = others_by_old_id
            else:
                del self._tools_by_old_id[old_id]
        for tool_id, tool in list(self.data_manager_tools.items()):
            if from_path(tool):
                del self.data_manager_tools[tool_id]
        tool_cache: ToolCache | None = getattr(self.app, "tool_cache", None)
        if tool_cache:
            tool_cache.expire_path(config_file)
        datatypes_registry = getattr(self.app, "datatypes_registry", None)
        if datatypes_registry:
            datatypes_registry.remove_converters(from_path)
        self._invalidate_tool_caches()

    def _loaded_from(self, config_file: StrPath) -> Callable[[Any], bool]:
        """A test for whether a tool was loaded from ``config_file``."""
        path = os.path.realpath(config_file)
        # A tool resolves its path when it loads. Resolving every tool's again here is slow with many tools.
        return lambda tool: tool.config_file == path

    def adopt_data_manager_tools(self, data_manager_tools: dict[str, "Tool"]) -> None:
        """Take over a previous toolbox's data manager tools, except those this toolbox refused to load."""
        self.data_manager_tools = {
            tool_id: tool for tool_id, tool in data_manager_tools.items() if tool.config_file not in self._refused_paths
        }

    def remove_tool_by_id(self, tool_id, remove_from_panel=True):
        """
        Attempt to remove the tool identified by 'tool_id'. Ignores
        tool lineage - so to remove a tool with potentially multiple
        versions send remove_from_panel=False and handle the logic of
        promoting the next newest version of the tool into the panel
        if needed.
        """
        if tool_id not in self._tools_by_id:
            message = f"No tool with id {escape(tool_id)}"
            status = "error"
        else:
            tool = self._tools_by_id[tool_id]
            del self._tools_by_id[tool_id]
            self._invalidate_tool_caches(tool_id)
            if tool.old_id:
                self._tools_by_old_id[tool.old_id].remove(tool)
            tool_cache: ToolCache | None = getattr(self.app, "tool_cache", None)
            if tool_cache:
                tool_cache.expire_tool(tool_id)
            if remove_from_panel:
                self._tool_panel.remove_tool(tool_id)
                if tool_id in self.data_manager_tools:
                    del self.data_manager_tools[tool_id]
            # TODO: do we need to manually remove from the integrated panel here?
            message = "Removed the tool:<br/>"
            message += f"<b>name:</b> {escape(tool.name)}<br/>"
            message += f"<b>id:</b> {escape(tool.id)}<br/>"
            message += f"<b>version:</b> {escape(tool.version)}"
            status = "done"
        return message, status

    def get_sections(self):
        """Return section id and name pairs.

        Only used by build_tool_panel_section_select_field in tool shed client code.
        """
        for v in self._tool_panel.values():
            if isinstance(v, ToolSection):
                yield (v.id, v.name)

    def find_section_id(self, tool_panel_section_id):
        """
        Find the section ID referenced by the key or return '' indicating
        no such section id.
        """
        if not tool_panel_section_id:
            tool_panel_section_id = ""
        else:
            if tool_panel_section_id not in self._tool_panel:
                # Hack introduced without comment in a29d54619813d5da992b897557162a360b8d610c-
                # not sure why it is needed.
                fixed_tool_panel_section_id = f"section_{tool_panel_section_id}"
                if fixed_tool_panel_section_id in self._tool_panel:
                    tool_panel_section_id = fixed_tool_panel_section_id
                else:
                    tool_panel_section_id = ""
        return tool_panel_section_id

    def tool_panel_contents(self, trans: "PanelViewTrans", view=None, **kwds):
        """Filter tool_panel contents for displaying for user."""
        if view is None:
            view = self._default_panel_view(trans)
        if view not in self._tool_panel_view_rendered:
            raise RequestParameterInvalidException(f"No panel view {view} found.")
        filter_method = self._build_filter_method(trans)

        def visible(tool: ToolLike) -> bool:
            return bool(filter_method(tool, panel_item_types.TOOL))

        tool_panel_view = self._tool_panel_view_rendered[view]
        top_level_tool_ids = set()
        for _, item_type, elt in tool_panel_view.panel_items_iter():
            # The My Tools view's Favorites section is intentionally empty
            # server-side — its tools are rendered client-side from the user's
            # preferences. `_filter_for_panel` prunes empty sections, so yield
            # this one verbatim and let the client populate it.
            if (
                view == MY_TOOLS_PANEL_VIEW_ID
                and item_type == panel_item_types.SECTION
                and getattr(elt, "id", None) == MY_TOOLS_PANEL_SECTION_ID
            ):
                yield elt
                continue
            elt = self._with_newest_versions(elt, item_type, visible)
            if item_type == panel_item_types.TOOL:
                if elt.id in top_level_tool_ids:
                    continue
                top_level_tool_ids.add(elt.id)
            elt = filter_method(elt, item_type)
            if elt:
                yield elt

    def get_tool_to_dict(
        self, trans: "ProvidesHistoryContext", tool: "Tool", tool_help: bool = False
    ) -> dict[str, Any]:
        """Return tool's panel payload.
        Use cache if present, store to cache otherwise.
        Note: The cached payload is specific to the calls from toolbox.

        Without ``tool_help`` the payload is the
        :class:`~galaxy.tool_util.toolbox.entry.ToolPanelEntry` contract;
        with it, the full ``to_dict`` including rendered help.
        """
        to_dict = None
        assert tool.id
        if not trans.user_is_admin:
            if not tool_help:
                to_dict = self._tool_to_dict_cache.get(tool.id)
            if not to_dict:
                to_dict = tool.to_dict(trans, tool_help=True) if tool_help else tool.to_panel_entry(trans)
                if not tool_help:
                    self._tool_to_dict_cache[tool.id] = to_dict
        else:
            if not tool_help:
                to_dict = self._tool_to_dict_cache_admin.get(tool.id)
            if not to_dict:
                to_dict = tool.to_dict(trans, tool_help=True) if tool_help else tool.to_panel_entry(trans)
                if not tool_help:
                    self._tool_to_dict_cache_admin[tool.id] = to_dict
        return to_dict

    def to_dict(
        self,
        trans: "PanelViewTrans",
        in_panel: bool = True,
        tool_help: bool = False,
        view: str | None = None,
        latest_only: bool = False,
        **kwds,
    ) -> list[dict[str, Any]]:
        """
        Create a dictionary representation of the toolbox.
        Uses primitive cache for toolbox-specific tool 'to_dict's.

        ``latest_only`` applies to the flat listing only, see :meth:`_listed_tools`.
        """
        rval = []
        if in_panel:
            panel_elts = list(self.tool_panel_contents(trans, view=view, **kwds))
            for elt in panel_elts:
                # Only use cache for objects that are Tools.
                if hasattr(elt, "tool_type"):
                    rval.append(self.get_tool_to_dict(trans, elt, tool_help=tool_help))
                else:
                    kwargs = dict(trans=trans, tool_help=tool_help, toolbox=self)
                    rval.append(elt.to_dict(**kwargs))
        else:
            for tool in self._listed_tools(trans, latest_only=latest_only):
                rval.append(self.get_tool_to_dict(trans, tool, tool_help=tool_help))
        return rval

    def tool_list_response(self, trans: "PanelViewTrans", latest_only: bool = False) -> ToolListResponse:
        """The flat tool listing (``to_dict(in_panel=False)``) as JSON bytes and an ETag.

        The filters run on every request, since admin and user filters may
        depend on who is asking, but each tool is serialized only once and
        then reused until it is reloaded or removed.
        """
        is_admin = trans.user_is_admin
        fragments = []
        etag_hash = hashlib.blake2b(digest_size=16)
        for tool in self._listed_tools(trans, latest_only=latest_only):
            assert tool.id
            key = (tool.id, is_admin)
            cached = self._tool_list_fragment_cache.get(key)
            if cached is None:
                fragment = safe_dumps(self.get_tool_to_dict(trans, tool)).encode()
                cached = (fragment, hashlib.blake2b(fragment, digest_size=16).digest())
                self._tool_list_fragment_cache[key] = cached
            fragments.append(cached[0])
            etag_hash.update(cached[1])
        return ToolListResponse(etag=f'"{etag_hash.hexdigest()}"', fragments=fragments)

    def _listed_tools(self, trans: "PanelViewTrans", latest_only: bool = False) -> list["Tool"]:
        """The tools the flat listing shows ``trans``'s user, in toolbox order.

        With ``latest_only``, each tool is listed only in the newest version
        the user can see, the version the panel views show (see
        :meth:`tool_panel_contents`).
        """
        filter_method = self._build_filter_method(trans)
        tools = [tool for _, tool in self.tools() if filter_method(tool, panel_item_types.TOOL)]
        if latest_only:
            listed_ids = {tool.id for tool in tools}

            def listed(tool: ToolLike) -> bool:
                return tool.id in listed_ids

            tools = [tool for tool in tools if self._newest_version(tool, listed) is tool]
        return tools

    def list_tools_by_id(self, trans: "ProvidesHistoryContext", tool_ids: Iterable[str]) -> list[dict[str, Any]]:
        """Flat listing entries for exactly ``tool_ids``, skipping unknown tools and tools hidden from the user.

        Lets a client that loaded the ``latest_only`` listing add the older
        versions that favorites or recently used tools still refer to.
        """
        filter_method = self._build_filter_method(trans)
        entries = []
        for tool_id in dict.fromkeys(tool_ids):
            tool = self._tools_by_id.get(tool_id)
            if tool is not None and filter_method(tool, panel_item_types.TOOL):
                entries.append(self.get_tool_to_dict(trans, tool))
        return entries

    def _tool_versions_newest_first(self) -> dict[str, list[ToolLike]]:
        """All versions of each tool, newest first, keyed by :func:`_versionless_tool_id`."""
        if self._versions_newest_first is None:
            versions: dict[str, list[ToolLike]] = {}
            for _, tool in self.tools():
                versions.setdefault(_versionless_tool_id(tool), []).append(tool)
            for tool_versions in versions.values():
                tool_versions.sort(key=lambda tool: cast("Tool", tool).version_object, reverse=True)
            self._versions_newest_first = versions
        return self._versions_newest_first

    def _newest_version(self, tool: ToolLike, visible: Callable[[ToolLike], bool]) -> ToolLike:
        """The newest version of ``tool`` that ``visible`` accepts, or ``tool`` if no newer version is accepted.

        ``visible`` applies the request's filters, which also drop hidden
        tools, so a version the user cannot see never replaces one they can.
        """
        for version in self._tool_versions_newest_first().get(_versionless_tool_id(tool), []):
            if version.id == tool.id:
                return tool
            if visible(version):
                return version
        return tool

    def _with_newest_versions(self, elt, item_type, visible: Callable[[ToolLike], bool]):
        """Show the newest version the user can see of each tool a panel element places.

        Within a section the toolbox already keeps only the newest version of
        a tool, but a section can still hold a version that was superseded by
        an update installed into another section.
        """
        if item_type == panel_item_types.TOOL:
            return self._newest_version(elt, visible)
        if item_type != panel_item_types.SECTION:
            return elt
        replacements = {}
        for key, section_item_type, section_item in elt.panel_items_iter():
            if section_item_type == panel_item_types.TOOL:
                newest = self._newest_version(section_item, visible)
                if newest is not section_item:
                    replacements[key] = newest
        if not replacements:
            return elt
        section = elt.copy()
        section.elems = ToolPanelElements()
        for key, value in elt.elems.items():
            if key in replacements:
                value = replacements[key]
                key = f"tool_{value.id}"
                if key in section.elems:
                    continue
            elif key in section.elems:
                # An older version placed above already took this tool's slot.
                continue
            section.elems[key] = value
        return section

    def materialize_tool(self, tool: ToolLike, *, reason: MaterializationReasonName) -> "Tool":
        """Return a fully parsed tool; eager toolboxes already hold one."""
        return cast("Tool", tool)

    def index_tool_files(self, path_guids: Mapping[str, str | None]) -> None:
        """Index tool files that no conf covers yet; eager toolboxes keep no index."""

    def to_panel_view(self, trans: "PanelViewTrans", view="default_panel_view", **kwds):
        """
        Create a panel view representation of the toolbox.
        Uses the structure:
            {section_id: { section but with .tools=List[all tool ids] }, ...}}
        """
        if view == "default_panel_view":
            view = self._default_panel_view(trans)
        view_contents: dict[str, dict] = {}
        panel_elts = self.tool_panel_contents(trans, view=view, **kwds)
        for elt in panel_elts:
            # Only use cache for objects that are Tools.
            if hasattr(elt, "tool_type"):
                view_contents[elt.id] = self.get_tool_to_dict(trans, elt, tool_help=False)
            else:
                kwargs = dict(trans=trans, tool_help=False, toolbox=self, only_ids=True)
                view_contents[elt.id] = elt.to_dict(**kwargs)
        return view_contents

    def _lineage_in_panel(self, panel_dict, tool=None, tool_lineage=None):
        """If tool with same lineage already in panel (or section) - find
        and return it. Otherwise return None.
        """
        if tool_lineage is None:
            assert tool is not None
            tool_lineage = tool.lineage
        if tool_lineage is not None:
            for lineage_tool_version in reversed(tool_lineage.get_versions()):
                lineage_tool = self._tool_from_lineage_version(lineage_tool_version)
                if lineage_tool:
                    lineage_id = lineage_tool.id
                    if panel_dict.has_tool_with_id(lineage_id):
                        return panel_dict.get_tool_with_id(lineage_id)
        else:
            log.warning("Could not find lineage for tool '%s'", tool.id)
        return None

    def _newer_tool(self, tool1, tool2):
        """Return True if tool1 is considered "newer" given its own lineage
        description.
        """
        return tool1.version_object > tool2.version_object

    def _tool_from_lineage_version(self, lineage_tool_version):
        if lineage_tool_version.id_based:
            return self._tools_by_id.get(lineage_tool_version.id)
        else:
            return self._tool_versions_by_id.get(lineage_tool_version.id, {}).get(lineage_tool_version.version)

    def _build_filter_method(self, trans: "ProvidesUserContext"):
        context = Bunch(toolbox=self, trans=trans)
        filters = self._filter_factory.build_filters(trans)
        return lambda element, item_type: _filter_for_panel(element, item_type, filters, context)

    @abc.abstractmethod
    def _looks_like_a_tool(self, path: str) -> bool: ...


def _tool_id_names_tool(tool_id: str, tool: ToolLike) -> bool:
    """Whether ``tool_id`` is ``tool``'s id, short (old) id or versionless guid.

    Tool Shed ids compare without their shed host, matching ``get_tool``'s
    lookup across the configured tool sheds.
    """
    names = {tool.id, tool.old_id, tool.id and remove_version_from_guid(tool.id)}
    return _without_shed_host(tool_id) in {_without_shed_host(name) for name in names if name}


def _without_shed_host(tool_id: str) -> str:
    return tool_id.split("/repos/", 1)[1] if is_shed_guid(tool_id) else tool_id


def _filter_for_panel(item, item_type, filters, context: Bunch):
    """
    Filters tool panel elements so that only those that are compatible
    with provided filters are kept.
    """

    def _apply_filter(filter_item, filter_list):
        for filter_method in filter_list:
            try:
                if not filter_method(context, filter_item):
                    return False
            except Exception as e:
                raise MessageException(f"Toolbox filter exception from '{filter_method.__name__}': {unicodify(e)}.")
        return True

    if item_type == panel_item_types.TOOL:
        if _apply_filter(item, filters["tool"]):
            return item
    elif item_type == panel_item_types.LABEL:
        if _apply_filter(item, filters["label"]):
            return item
    elif item_type == panel_item_types.SECTION:
        # Filter section item-by-item. Only show a label if there are
        # non-filtered tools below it.

        if _apply_filter(item, filters["section"]):
            cur_label_key = None
            tools_under_label = False
            filtered_elems = item.elems.copy()
            for key, section_item_type, section_item in item.panel_items_iter():
                if section_item_type == panel_item_types.TOOL:
                    # Filter tool.
                    if _apply_filter(section_item, filters["tool"]):
                        tools_under_label = True
                    else:
                        del filtered_elems[key]
                elif section_item_type == panel_item_types.LABEL:
                    # If there is a label and it does not have tools,
                    # remove it.
                    if cur_label_key and (not tools_under_label or not _apply_filter(section_item, filters["label"])):
                        del filtered_elems[cur_label_key]

                    # Reset attributes for new label.
                    cur_label_key = key
                    tools_under_label = False

            # Handle last label.
            if cur_label_key and not tools_under_label:
                del filtered_elems[cur_label_key]

            # Only return section if there are elements.
            if len(filtered_elems) != 0:
                copy = item.copy()
                copy.elems = filtered_elems
                return copy

    return None
